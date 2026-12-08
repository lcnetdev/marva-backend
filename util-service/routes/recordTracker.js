/**
 * Record Tracker Routes
 *
 * The dashboard's page for the record tracker's report (what changed in FOLIO after Marva),
 * and the proxy it reads through: the record-tracker container has no auth of its own and is
 * only reachable inside the docker network. Same login as the dashboard.
 *
 * - GET /record-tracker           the page
 * - GET /record-tracker/report    ?from=&to= | ?last=, &version=, &folioVersion=, &tag=,
 *                                 &examples=, &top=, &format=text
 * - GET /record-tracker/session   ?eId=[&format=text]   every difference of one session
 * - GET /record-tracker/record    ?eId=                 its three records side by side
 */

const express = require('express');
const { hasDeployAuth } = require('../config');
const recordTracker = require('../services/recordTrackerService');

/**
 * Create record tracker routes
 * @returns {Router} Express router
 */
function createRecordTrackerRoutes() {
  const router = express.Router();

  const authorized = (req, res) => {
    if (hasDeployAuth(req)) return true;
    res.set('WWW-Authenticate', 'Basic').status(401).send('Authentication required.');
    return false;
  };

  const pass = async (res, ask) => {
    if (!recordTracker.enabled()) {
      return res.status(503).json({ status: 'off', messages: ['The record tracker is not turned on (RECORD_TRACKER_URL is not set).'] });
    }
    try {
      const answer = await ask();
      res.status(answer.status).set('Content-Type', answer.contentType).send(answer.body);
    } catch (err) {
      console.error('[record-tracker] report failed:', err.message);
      res.status(502).json({ status: 'upstream_error', messages: ['The record tracker did not answer: ' + err.message] });
    }
  };

  router.get('/record-tracker', (req, res) => {
    if (!authorized(req, res)) return;
    res.render('record-tracker', { enabled: recordTracker.enabled() });
  });

  router.get('/record-tracker/report', async (req, res) => {
    if (!authorized(req, res)) return;
    await pass(res, () => recordTracker.report(req.query));
  });

  router.get('/record-tracker/session', async (req, res) => {
    if (!authorized(req, res)) return;
    await pass(res, () => recordTracker.sessionReport(req.query));
  });

  router.get('/record-tracker/record', async (req, res) => {
    if (!authorized(req, res)) return;
    await pass(res, () => recordTracker.recordView(req.query));
  });

  return router;
}

module.exports = { createRecordTrackerRoutes };
