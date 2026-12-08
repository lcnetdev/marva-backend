/**
 * Record Tracker Service
 *
 * Tells the record-tracker container (see ../../record-tracker/README.md) when a record is
 * loaded into the editor and when it is posted, so it can keep the record's MARC as FOLIO
 * had it before, as Marva posted it, and as FOLIO has it afterwards.
 *
 * Off unless RECORD_TRACKER_URL is set. Telling the tracker about a load or a post is never
 * awaited by a request and never throws: the tracker being down or slow must not get in a
 * cataloger's way. Asking it for a report (the dashboard's Record Tracker page) is awaited.
 */

const got = require('got').got;
const { config } = require('../config');

// the events the tracker acts on; everything else in the event log stays here
const TRACKED_EVENTS = new Set([
  'LOAD_FROM_LCCN',      // a record that is in FOLIO was loaded: the tracker reads FOLIO's MARC now
  'LOAD_FROM_COPYCAT',   // a new record from OCLC: nothing in FOLIO yet
  'CREATED_RECORD',      // a new record from scratch: nothing in FOLIO yet
  'CLICKED_OPEN_LCAP'    // "Open in LCAP" after a post: the import into FOLIO follows this
]);

function enabled() {
  return !!config.recordTracker.url;
}

function send(path, json) {
  const url = config.recordTracker.url.replace(/\/+$/, '') + path;
  got.post(url, {
    json,
    throwHttpErrors: false,
    retry: { limit: 0 },
    timeout: { request: config.recordTracker.timeout }
  }).then((response) => {
    if (response.statusCode >= 400) {
      console.warn(`[record-tracker] ${path} answered ${response.statusCode}: ${String(response.body).slice(0, 300)}`);
    }
  }).catch((err) => {
    console.warn(`[record-tracker] ${path} failed: ${err.message}`);
  });
}

/**
 * Pass on an event that was just written to the event log
 * @param {object} event - { eventType, eId, lccn, instanceId, username, region }
 * @returns {boolean} whether it was sent
 */
function notifyEvent(event) {
  try {
    if (!enabled() || !event || !TRACKED_EVENTS.has(event.eventType)) return false;
    send('/event', {
      eventType: event.eventType,
      eId: event.eId,
      lccn: event.lccn,
      instanceId: event.instanceId,
      username: event.username,
      region: event.region
    });
    return true;
  } catch (err) {
    console.warn('[record-tracker] notifyEvent error (non-fatal):', err.message);
    return false;
  }
}

/**
 * Pass on a bib record that was just posted
 * @param {object} post - { eId, rdfxml, username, region }
 * @returns {boolean} whether it was sent
 */
function notifyPublish(post) {
  try {
    if (!enabled() || !post || !post.rdfxml) return false;
    send('/publish', {
      eId: post.eId,
      rdfxml: post.rdfxml,
      username: post.username,
      region: post.region
    });
    return true;
  } catch (err) {
    console.warn('[record-tracker] notifyPublish error (non-fatal):', err.message);
    return false;
  }
}

// what the report takes (record-tracker/report.py); anything else in a query is left out
const REPORT_PARAMS = ['from', 'to', 'last', 'version', 'folioVersion', 'tag', 'examples', 'top', 'format'];
const SESSION_PARAMS = ['eId', 'format'];

async function ask(path, query, names) {
  const searchParams = {};
  for (const name of names) {
    if (typeof query[name] === 'string' && query[name].trim() !== '') {
      searchParams[name] = query[name].trim();
    }
  }
  const response = await got.get(config.recordTracker.url.replace(/\/+$/, '') + path, {
    searchParams,
    responseType: 'text',
    throwHttpErrors: false,
    retry: { limit: 0 },
    timeout: { request: config.recordTracker.reportTimeout }
  });
  return {
    status: response.statusCode,
    contentType: (response.headers && response.headers['content-type']) || 'application/json; charset=utf-8',
    body: response.body
  };
}

/**
 * What changed in FOLIO after Marva over a range of dates
 * @param {object} query - from, to, last, version, folioVersion, tag, examples, top, format
 * @returns {Promise<{status: number, contentType: string, body: string}>} the tracker's answer
 */
function report(query) {
  return ask('/report', query || {}, REPORT_PARAMS);
}

/**
 * Every difference of one session
 * @param {object} query - eId, format
 * @returns {Promise<{status: number, contentType: string, body: string}>} the tracker's answer
 */
function sessionReport(query) {
  return ask('/report/session', query || {}, SESSION_PARAMS);
}

/**
 * One session's three records side by side: FOLIO before Marva, the conversion, FOLIO afterwards
 * @param {object} query - eId
 * @returns {Promise<{status: number, contentType: string, body: string}>} the tracker's answer
 */
function recordView(query) {
  return ask('/report/record', query || {}, ['eId']);
}

module.exports = { enabled, notifyEvent, notifyPublish, report, sessionReport, recordView, TRACKED_EVENTS };
