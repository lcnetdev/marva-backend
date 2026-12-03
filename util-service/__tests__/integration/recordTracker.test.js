const express = require('express');
const request = require('supertest');
const jwt = require('jsonwebtoken');
const { MongoClient } = require('mongodb');

// got is ESM and does not load under jest: stand in for it. MarkLogic and the tracker are
// both reached through got.post, told apart by URL.
const mockPost = jest.fn();
jest.mock('got', () => ({ got: Object.assign(jest.fn(), { post: (...args) => mockPost(...args) }) }));

const { config } = require('../../config');
const recordTracker = require('../../services/recordTrackerService');
const { createEventsRoutes } = require('../../routes/events');
const { createPublishingRoutes } = require('../../routes/publishing');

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
