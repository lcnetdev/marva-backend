const express = require('express');
const mongo = require('mongodb');
const jwt = require('jsonwebtoken');
const request = require('supertest');
const { createTestApp, createBasicAuthHeader } = require('../helpers/testServer');
const { connectTestDb, closeTestDb, seedCollection, clearCollection, getTestDb } = require('../helpers/testDb');
const { idGeneration } = require('../helpers/fixtures');
const { createIdsRoutes } = require('../../routes/ids');
const { config } = require('../../config');

describe('ID Generation', () => {
  let app;
  let mongoUri;

  beforeAll(async () => {
    mongoUri = global.__MONGO_URI__;
    await connectTestDb();
  });

  afterAll(async () => {
    await closeTestDb();
  });

  beforeEach(async () => {
    await clearCollection('lccnNACO');
    await clearCollection('marva001');
    app = createTestApp(mongoUri);
  });

  describe('LCCN NACO ID Generation', () => {
    describe('GET /lccnnaco', () => {
      it('should return ID and increment on call', async () => {
        const response = await request(app)
          .get('/lccnnaco')
          .expect(200);

        expect(response.body).toHaveProperty('id');
        expect(typeof response.body.id).toBe('number');
      });

      it('should increment ID on subsequent calls', async () => {
        const response1 = await request(app).get('/lccnnaco').expect(200);
        const response2 = await request(app).get('/lccnnaco').expect(200);

        expect(response2.body.id).toBe(response1.body.id + 1);
      });

      it('should handle concurrent requests correctly', async () => {
        const requests = Array(5).fill().map(() =>
          request(app).get('/lccnnaco')
        );

        const responses = await Promise.all(requests);
        const ids = responses.map(r => r.body.id);

        // All IDs should be unique
        const uniqueIds = new Set(ids);
        expect(uniqueIds.size).toBe(5);
      });

      it('should return sequential IDs', async () => {
        const ids = [];
        for (let i = 0; i < 5; i++) {
          const response = await request(app).get('/lccnnaco').expect(200);
          ids.push(response.body.id);
        }

        // Verify sequential increment
        for (let i = 1; i < ids.length; i++) {
          expect(ids[i]).toBe(ids[i - 1] + 1);
        }
      });
    });

    describe('GET /lccnnaco/set/:set', () => {
      it('should require basic authentication', async () => {
        const response = await request(app)
          .get('/lccnnaco/set/2025800001')
          .expect(401);

        expect(response.text).toContain('Authentication required');
      });

      it('should reject invalid credentials', async () => {
        const response = await request(app)
          .get('/lccnnaco/set/2025800001')
          .set('Authorization', createBasicAuthHeader('wrong', 'credentials'))
          .expect(401);

        expect(response.text).toContain('Authentication required');
      });

      it('should set ID to specified value with valid credentials', async () => {
        const password = process.env.DEPLOYPW.replace(/"/g, '');

        const setResponse = await request(app)
          .get('/lccnnaco/set/2025800001')
          .set('Authorization', createBasicAuthHeader(password, password))
          .expect(200);

        expect(setResponse.text).toContain('Set to:2025800001');

        // Verify the ID was set
        const getResponse = await request(app).get('/lccnnaco').expect(200);
        expect(getResponse.body.id).toBe(2025800002); // +1 because GET increments
      });

      it('should handle non-numeric values gracefully', async () => {
        const password = process.env.DEPLOYPW.replace(/"/g, '');

        const response = await request(app)
          .get('/lccnnaco/set/notanumber')
          .set('Authorization', createBasicAuthHeader(password, password))
          .expect(400);

        expect(response.text).toContain('Invalid');
      });
    });
  });

  describe('MARVA 001 ID Generation', () => {
    describe('GET /marva001', () => {
      it('should return ID with "in0" prefix', async () => {
        const response = await request(app)
          .get('/marva001')
          .expect(200);

        expect(response.body).toHaveProperty('marva001');
        expect(response.body.marva001).toMatch(/^in0\d+$/);
      });

      it('should increment ID on subsequent calls', async () => {
        const response1 = await request(app).get('/marva001').expect(200);
        const response2 = await request(app).get('/marva001').expect(200);

        // Extract numeric part after 'in0'
        const num1 = parseInt(response1.body.marva001.replace('in0', ''));
        const num2 = parseInt(response2.body.marva001.replace('in0', ''));

        expect(num2).toBe(num1 + 1);
      });

      it('should return sequential IDs', async () => {
        const ids = [];
        for (let i = 0; i < 5; i++) {
          const response = await request(app).get('/marva001').expect(200);
          ids.push(parseInt(response.body.marva001.replace('in0', '')));
        }

        // Verify sequential increment
        for (let i = 1; i < ids.length; i++) {
          expect(ids[i]).toBe(ids[i - 1] + 1);
        }
      });

      it('should handle concurrent requests', async () => {
        const requests = Array(5).fill().map(() =>
          request(app).get('/marva001')
        );

        const responses = await Promise.all(requests);
        const ids = responses.map(r => parseInt(r.body.marva001.replace('in0', '')));

        // All IDs should be unique
        const uniqueIds = new Set(ids);
        expect(uniqueIds.size).toBe(5);
      });
    });

    describe('GET /marva001/set/:set', () => {
      it('should require basic authentication', async () => {
        const response = await request(app)
          .get('/marva001/set/1270000001')
          .expect(401);

        expect(response.text).toContain('Authentication required');
      });

      it('should reject invalid credentials', async () => {
        const response = await request(app)
          .get('/marva001/set/1270000001')
          .set('Authorization', createBasicAuthHeader('wrong', 'credentials'))
          .expect(401);

        expect(response.text).toContain('Authentication required');
      });

      it('should set ID to specified value with valid credentials', async () => {
        const password = process.env.DEPLOYPW.replace(/"/g, '');

        const setResponse = await request(app)
          .get('/marva001/set/1270000001')
          .set('Authorization', createBasicAuthHeader(password, password))
          .expect(200);

        expect(setResponse.text).toContain('Set "marva001" to:1270000001');

        // Verify the ID was set
        const getResponse = await request(app).get('/marva001').expect(200);
        expect(getResponse.body.marva001).toBe('in01270000001');
      });
    });
  });
});

// the real router on a bare express app, with its counters stored the way server.js stores them
describe('ID routes (routes/ids.js)', () => {
  const thisYear = new Date().getFullYear();
  const yy = (year) => String(year).slice(-2);
  const bearer = 'Bearer ' + jwt.sign({ username: 'alice' }, config.jwt.secret, { expiresIn: '1h' });
  const deploy = createBasicAuthHeader('deploypw', 'deploypw');
  let deployPw;

  beforeAll(async () => {
    await connectTestDb();
    deployPw = config.auth.deployPw;
    config.auth.deployPw = 'deploypw';
  });

  afterAll(async () => {
    config.auth.deployPw = deployPw;
    await closeTestDb();
  });

  // an app whose counters start at these values, as util does after reading them at startup
  async function appWith({ naco = 2026541580, marva001 = 1260006946 } = {}) {
    const db = getTestDb();
    await clearCollection('lccnNACO');
    await clearCollection('marva001');
    await db.collection('lccnNACO').insertOne({ id: naco });
    await db.collection('marva001').insertOne({ id: marva001 });
    const nacoIdObj = await db.collection('lccnNACO').findOne({});
    const marva001Obj = await db.collection('marva001').findOne({});

    const app = express();
    app.use('/', createIdsRoutes({
      getDb: () => getTestDb(),
      mongo,
      getNacoIdObj: () => nacoIdObj,
      setNacoIdObj: () => {},
      getMarva001Obj: () => marva001Obj,
      setMarva001Obj: () => {}
    }));
    return app;
  }

  const stored = async (name) => (await getTestDb().collection(name).findOne({})).id;
  // handing out a number answers before it saves, so give that write a moment
  const storedAfterMint = async (name, expected) => {
    for (let i = 0; i < 100 && (await stored(name)) !== expected; i++) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    return stored(name);
  };
  const marva001 = async (app) => (await request(app).get('/marva001').set('Authorization', bearer).expect(200)).body.marva001;

  describe('GET /marva001 at a change of year', () => {
    it('starts the current year at serial 0000000 on the first request, in any month', async () => {
      const app = await appWith({ marva001: Number('1' + yy(thisYear - 1) + '0006946') });

      expect(await marva001(app)).toBe('in01' + yy(thisYear) + '0000000');
      expect(await marva001(app)).toBe('in01' + yy(thisYear) + '0000001');
      const next = Number('1' + yy(thisYear) + '0000002');
      expect(await storedAfterMint('marva001', next)).toBe(next);
    });

    it('goes straight to the current year from a counter several years behind', async () => {
      const app = await appWith({ marva001: Number('1' + yy(thisYear - 3) + '0000456') });

      expect(await marva001(app)).toBe('in01' + yy(thisYear) + '0000000');
    });

    it('leaves a counter of the current year alone', async () => {
      const app = await appWith({ marva001: Number('1' + yy(thisYear) + '0006946') });

      expect(await marva001(app)).toBe('in01' + yy(thisYear) + '0006946');
      expect(await marva001(app)).toBe('in01' + yy(thisYear) + '0006947');
    });

    it('leaves a counter set ahead to next year alone', async () => {
      const app = await appWith({ marva001: Number('1' + yy(thisYear + 1) + '0000005') });

      expect(await marva001(app)).toBe('in01' + yy(thisYear + 1) + '0000005');
    });
  });

  describe('GET /lccnnaco', () => {
    it('does not change year by itself', async () => {
      const app = await appWith({ naco: (thisYear - 1) * 1000000 + 541580 });

      const response = await request(app).get('/lccnnaco').set('Authorization', bearer).expect(200);
      expect(response.body.id).toBe((thisYear - 1) * 1000000 + 541581);
    });
  });

  describe('setting a counter', () => {
    it('saves /lccnnaco/set at once, and the next number is the value + 1', async () => {
      const app = await appWith();

      const response = await request(app).get('/lccnnaco/set/2027500000').set('Authorization', deploy).expect(200);
      expect(response.text).toBe('Set to:2027500000');
      expect(await stored('lccnNACO')).toBe(2027500000);

      const next = await request(app).get('/lccnnaco').set('Authorization', bearer).expect(200);
      expect(next.body.id).toBe(2027500001);
      expect(await storedAfterMint('lccnNACO', 2027500001)).toBe(2027500001);
    });

    it('saves /marva001/set at once, and the next number is the value itself', async () => {
      const app = await appWith();
      const value = Number('1' + yy(thisYear + 1) + '0000000');

      const response = await request(app).get('/marva001/set/' + value).set('Authorization', deploy).expect(200);
      expect(response.text).toBe('Set "marva001" to:' + value);
      expect(await stored('marva001')).toBe(value);

      expect(await marva001(app)).toBe('in0' + value);
    });

    it('says so when the value could not be saved', async () => {
      const app = await appWith();
      // the stored counters are replaced under a running util, as a restore does
      await getTestDb().collection('lccnNACO').deleteMany({});
      await getTestDb().collection('marva001').deleteMany({});

      const naco = await request(app).get('/lccnnaco/set/2027500000').set('Authorization', deploy).expect(500);
      expect(naco.text).toContain('in memory only');
      const m001 = await request(app).get('/marva001/set/1270000000').set('Authorization', deploy).expect(500);
      expect(m001.text).toContain('in memory only');
    });

    it('still requires deploy authentication', async () => {
      const app = await appWith();

      await request(app).get('/lccnnaco/set/2027500000').expect(401);
      await request(app).get('/marva001/set/1270000000').set('Authorization', bearer).expect(401);
      expect(await stored('lccnNACO')).toBe(2026541580);
      expect(await stored('marva001')).toBe(1260006946);
    });
  });
});
