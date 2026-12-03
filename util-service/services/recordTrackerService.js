/**
 * Record Tracker Service
 *
 * Tells the record-tracker container (see ../../record-tracker/README.md) when a record is
 * loaded into the editor and when it is posted, so it can keep the record's MARC as FOLIO
 * had it before, as Marva posted it, and as FOLIO has it afterwards.
 *
 * Off unless RECORD_TRACKER_URL is set. Nothing here is awaited by a request and nothing
 * here throws: the tracker being down or slow must never get in a cataloger's way.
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

module.exports = { notifyEvent, notifyPublish, TRACKED_EVENTS };
