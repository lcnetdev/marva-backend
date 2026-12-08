const express = require('express');
const request = require('supertest');
const jwt = require('jsonwebtoken');
const { MongoClient } = require('mongodb');

// got is ESM and does not load under jest: stand in for it. MarkLogic and the tracker are
// both reached through got.post, told apart by URL.
const mockPost = jest.fn();
const mockGet = jest.fn();
jest.mock('got', () => ({
  got: Object.assign(jest.fn(), { post: (...args) => mockPost(...args), get: (...args) => mockGet(...args) })
}));

const { config } = require('../../config');
const recordTracker = require('../../services/recordTrackerService');
const { createEventsRoutes } = require('../../routes/events');
const { createPublishingRoutes } = require('../../routes/publishing');
const { createRecordTrackerRoutes } = require('../../routes/recordTracker');
const path = require('path');
const ejs = require('ejs');

const TRACKER = 'http://record-tracker:8080';
const auth = 'Bearer ' + jwt.sign({ username: 'alice', email: 'alice@loc.gov' }, config.jwt.secret, { expiresIn: '1h' });
const rdfxml = '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:bf="http://id.loc.gov/ontologies/bibframe/">'
  + '<bf:Instance rdf:about="http://id.loc.gov/resources/instances/23841762"/></rdf:RDF>';

const trackerCalls = () => mockPost.mock.calls.filter(([url]) => String(url).startsWith(TRACKER));

describe('record tracker hooks', () => {
  let client;
  let app;

  beforeAll(async () => {
    client = await MongoClient.connect(global.__MONGO_URI__);
  });

  afterAll(async () => {
    await client.close();
  });

  beforeEach(() => {
    mockPost.mockReset();
    mockPost.mockImplementation(async (url) => (
      String(url).startsWith(TRACKER)
        ? { statusCode: 200, body: '{"status":"tracked"}' }
        : { statusCode: 201, body: '', headers: { location: '/resources/instances/23841762' } }
    ));
    config.recordTracker.url = TRACKER;
    config.marklogic.production.postUrl = 'production.example.com';
    config.marklogic.staging.postUrl = 'staging.example.com';
    const getDb = () => client.db('record_tracker_hooks');
    app = express();
    app.use(express.json({ limit: '15mb' }));
    app.use('/', createEventsRoutes({ getDb }));
    app.use('/', createPublishingRoutes({ postLog: [], getDb }));
  });

  afterEach(() => {
    config.recordTracker.url = '';
  });

  describe('POST /events', () => {
    const load = { username: 'alice', eventType: 'LOAD_FROM_LCCN', eId: 'e1791892825846', lccn: '  2023522364',
      instanceId: 'http://id.loc.gov/resources/instances/23841762' };

    it('passes a load on to the tracker', async () => {
      await request(app).post('/events').set('Authorization', auth).send(load).expect(201);
      const calls = trackerCalls();
      expect(calls).toHaveLength(1);
      expect(calls[0][0]).toBe(`${TRACKER}/event`);
      expect(calls[0][1].json).toEqual({ eventType: 'LOAD_FROM_LCCN', eId: 1791892825846, lccn: '  2023522364',
        instanceId: '23841762', username: 'alice', region: expect.any(String) });
    });

    it.each(['LOAD_FROM_COPYCAT', 'CREATED_RECORD', 'CLICKED_OPEN_LCAP'])('passes %s on', async (eventType) => {
      await request(app).post('/events').set('Authorization', auth).send({ ...load, eventType }).expect(201);
      expect(trackerCalls()).toHaveLength(1);
    });

    it.each(['SAVED_RECORD', 'PUBLISHED_RECORD', 'LCAP_SYNC_REQ', 'PUBLISHED_NAR'])('keeps %s to the event log', async (eventType) => {
      await request(app).post('/events').set('Authorization', auth).send({ ...load, eventType }).expect(201);
      expect(trackerCalls()).toHaveLength(0);
    });

    it('sends nothing when no tracker is configured', async () => {
      config.recordTracker.url = '';
      await request(app).post('/events').set('Authorization', auth).send(load).expect(201);
      expect(trackerCalls()).toHaveLength(0);
    });

    it('logs the event even if the tracker is down', async () => {
      mockPost.mockImplementation(async () => { throw new Error('ECONNREFUSED'); });
      const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
      await request(app).post('/events').set('Authorization', auth).send(load).expect(201);
      await new Promise((resolve) => setImmediate(resolve));
      expect(warn).toHaveBeenCalledWith(expect.stringContaining('ECONNREFUSED'));
      warn.mockRestore();
    });
  });

  describe('POST /publish', () => {
    const body = { name: 'abc', rdfxml, eid: 'e1791892825846', hub: false };

    it('passes a posted bib record on to the tracker', async () => {
      const res = await request(app).post('/publish/production').set('Authorization', auth).send(body).expect(200);
      expect(res.body.publish.status).toBe('published');
      const calls = trackerCalls();
      expect(calls).toHaveLength(1);
      expect(calls[0][0]).toBe(`${TRACKER}/publish`);
      expect(calls[0][1].json).toEqual({ eId: 'e1791892825846', rdfxml, username: 'alice', region: 'production' });
    });

    it('does not pass a hub on', async () => {
      await request(app).post('/publish/production').set('Authorization', auth).send({ ...body, hub: true }).expect(200);
      expect(trackerCalls()).toHaveLength(0);
    });

    it('does not pass a staging post on', async () => {
      jest.spyOn(console, 'log').mockImplementation(() => {});
      await request(app).post('/publish/staging').set('Authorization', auth).send(body).expect(200);
      console.log.mockRestore();
      expect(trackerCalls()).toHaveLength(0);
    });

    it('does not pass a refused post on', async () => {
      mockPost.mockImplementation(async (url) => {
        if (String(url).startsWith(TRACKER)) return { statusCode: 200, body: '' };
        const err = new Error('Response code 500');
        err.response = { statusCode: 500, body: 'no' };
        throw err;
      });
      await request(app).post('/publish/production').set('Authorization', auth).send(body).expect(500);
      expect(trackerCalls()).toHaveLength(0);
    });

    it('answers the post even if the tracker is down', async () => {
      mockPost.mockImplementation(async (url) => {
        if (String(url).startsWith(TRACKER)) throw new Error('ECONNREFUSED');
        return { statusCode: 201, body: '', headers: {} };
      });
      const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
      const res = await request(app).post('/publish/production').set('Authorization', auth).send(body).expect(200);
      expect(res.body.publish.status).toBe('published');
      warn.mockRestore();
    });
  });

  it('only acts on the events the tracker knows', () => {
    expect([...recordTracker.TRACKED_EVENTS].sort()).toEqual(
      ['CLICKED_OPEN_LCAP', 'CREATED_RECORD', 'LOAD_FROM_COPYCAT', 'LOAD_FROM_LCCN']);
    expect(recordTracker.notifyEvent({ eventType: 'SAVED_RECORD' })).toBe(false);
    expect(recordTracker.notifyPublish({ eId: 'e1' })).toBe(false);
  });
});

describe('record tracker report page', () => {
  const login = 'Basic ' + Buffer.from('deploypw:deploypw').toString('base64');
  const report = { rulesVersion: 1, sessions: { posted: 5, compared: 4 }, groups: [] };
  let app;
  let deployPw;

  beforeEach(() => {
    mockGet.mockReset();
    mockGet.mockImplementation(async () => ({
      statusCode: 200, headers: { 'content-type': 'application/json; charset=utf-8' }, body: JSON.stringify(report)
    }));
    deployPw = config.auth.deployPw;
    config.auth.deployPw = 'deploypw';
    config.recordTracker.url = TRACKER;
    app = express();
    app.set('view engine', 'ejs');
    app.set('views', path.join(__dirname, '..', '..', 'views'));
    app.use('/', createRecordTrackerRoutes());
  });

  afterEach(() => {
    config.auth.deployPw = deployPw;
    config.recordTracker.url = '';
  });

  it.each(['/record-tracker', '/record-tracker/report?last=7d', '/record-tracker/session?eId=e1', '/record-tracker/record?eId=e1'])('%s wants the dashboard login', async (url) => {
    const res = await request(app).get(url).expect(401);
    expect(res.headers['www-authenticate']).toBe('Basic');
    await request(app).get(url).set('Authorization', 'Basic ' + Buffer.from('x:y').toString('base64')).expect(401);
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('serves the page', async () => {
    const res = await request(app).get('/record-tracker').set('Authorization', login).expect(200);
    expect(res.text).toContain('what changed in FOLIO after Marva');
    expect(res.text).toContain('id="rt-form"');
  });

  it('says so on the page when the tracker is off', async () => {
    config.recordTracker.url = '';
    const res = await request(app).get('/record-tracker').set('Authorization', login).expect(200);
    expect(res.text).toContain('not turned on');
    expect(res.text).not.toContain('id="rt-form"');
  });

  it('asks the tracker for the report with the options it knows', async () => {
    const res = await request(app)
      .get('/record-tracker/report?from=2026-12-03&to=2026-12-05&version=3.3.0&folioVersion=v3.3-dev&tag=300&examples=2&top=0&evil=1&last=')
      .set('Authorization', login).expect(200);
    expect(res.body).toEqual(report);
    expect(mockGet).toHaveBeenCalledTimes(1);
    const [url, options] = mockGet.mock.calls[0];
    expect(url).toBe(`${TRACKER}/report`);
    expect(options.searchParams).toEqual({ from: '2026-12-03', to: '2026-12-05', version: '3.3.0',
      folioVersion: 'v3.3-dev', tag: '300', examples: '2', top: '0' });
    expect(options.timeout.request).toBe(config.recordTracker.reportTimeout);
  });

  it('passes the text form on as text', async () => {
    mockGet.mockImplementation(async () => ({
      statusCode: 200, headers: { 'content-type': 'text/plain; charset=utf-8' }, body: 'What changed in FOLIO after Marva\n'
    }));
    const res = await request(app).get('/record-tracker/report?last=7d&format=text').set('Authorization', login).expect(200);
    expect(res.headers['content-type']).toMatch(/^text\/plain/);
    expect(res.text).toBe('What changed in FOLIO after Marva\n');
    expect(mockGet.mock.calls[0][1].searchParams).toEqual({ last: '7d', format: 'text' });
  });

  it('passes on what the tracker says about a bad date', async () => {
    mockGet.mockImplementation(async () => ({
      statusCode: 400, headers: { 'content-type': 'application/json; charset=utf-8' },
      body: '{"status":"bad_request","messages":["not a date: \'someday\'"]}'
    }));
    const res = await request(app).get('/record-tracker/report?from=someday').set('Authorization', login).expect(400);
    expect(res.body.messages[0]).toContain('not a date');
  });

  it('asks the tracker for one session', async () => {
    mockGet.mockImplementation(async () => ({
      statusCode: 200, headers: { 'content-type': 'application/json; charset=utf-8' }, body: '{"status":"ok","sessions":[]}'
    }));
    const res = await request(app).get('/record-tracker/session?eId=e1796302287421&tag=300').set('Authorization', login).expect(200);
    expect(res.body).toEqual({ status: 'ok', sessions: [] });
    expect(mockGet.mock.calls[0][0]).toBe(`${TRACKER}/report/session`);
    expect(mockGet.mock.calls[0][1].searchParams).toEqual({ eId: 'e1796302287421' });
  });

  it('asks the tracker for the three records of a session side by side', async () => {
    const answer = { status: 'ok', sessions: [{ eId: 1796302287421, rows: [{ tag: '300', before: null, post: '300 ## $a 1 volume', folio: '300 ## $a 1 volume ;' }] }] };
    mockGet.mockImplementation(async () => ({
      statusCode: 200, headers: { 'content-type': 'application/json; charset=utf-8' }, body: JSON.stringify(answer)
    }));
    const res = await request(app).get('/record-tracker/record?eId=e1796302287421&format=text').set('Authorization', login).expect(200);
    expect(res.body).toEqual(answer);
    expect(mockGet.mock.calls[0][0]).toBe(`${TRACKER}/report/record`);
    expect(mockGet.mock.calls[0][1].searchParams).toEqual({ eId: 'e1796302287421' });
  });

  it('answers 503 when the tracker is off', async () => {
    config.recordTracker.url = '';
    const res = await request(app).get('/record-tracker/report?last=7d').set('Authorization', login).expect(503);
    expect(res.body.status).toBe('off');
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('answers 502 when the tracker is down', async () => {
    mockGet.mockImplementation(async () => { throw new Error('ECONNREFUSED'); });
    const error = jest.spyOn(console, 'error').mockImplementation(() => {});
    const res = await request(app).get('/record-tracker/report?last=7d').set('Authorization', login).expect(502);
    expect(res.body.messages[0]).toContain('ECONNREFUSED');
    error.mockRestore();
  });

  it('is linked from the dashboard, which says when the tracker is off', async () => {
    const data = { editorVersionStage: { major: 0, minor: 0, patch: 0 }, editorVersion: { major: 0, minor: 0, patch: 0 },
      config: {}, deployInfo: {} };
    const dashboard = path.join(__dirname, '..', '..', 'views', 'index.ejs');
    const on = await ejs.renderFile(dashboard, { ...data, recordTrackerEnabled: true });
    expect(on).toContain('href="./record-tracker"');
    expect(on).not.toContain('not turned on for this server');
    for (const off of [{ ...data, recordTrackerEnabled: false }, data]) {
      const html = await ejs.renderFile(dashboard, off);
      expect(html).toContain('href="./record-tracker"');
      expect(html).toContain('not turned on for this server');
    }
  });
});
