/**
 * ID Generation Routes
 *
 * Handles ID generation for:
 * - /lccnnaco - LCCN NACO number generation
 * - /marva001 - MARVA 001 number generation
 */

const express = require('express');
const { hasDeployAuth } = require('../config');
const { COLLECTIONS } = require('../db/collections');
const { requireAuth } = require('../middleware/jwtAuth');

/**
 * Create ID generation routes
 * @param {object} options - Configuration options
 * @param {function} options.getDb - Function to get database instance
 * @param {object} options.mongo - MongoDB module (for ObjectID)
 * @param {function} options.getNacoIdObj - Function to get current NACO ID object
 * @param {function} options.setNacoIdObj - Function to set NACO ID object
 * @param {function} options.getMarva001Obj - Function to get current MARVA001 ID object
 * @param {function} options.setMarva001Obj - Function to set MARVA001 ID object
 * @returns {Router} Express router
 */
function createIdsRoutes(options) {
  const router = express.Router();

  const {
    getDb,
    mongo,
    getNacoIdObj,
    setNacoIdObj,
    getMarva001Obj,
    setMarva001Obj
  } = options;

  /**
   * Write a counter's current value to its collection, which is all that survives a restart.
   * @returns {Promise<boolean>} false if there is no stored document to write to
   */
  async function saveCounter(collectionName, counter) {
    const db = getDb();
    if (!db || !counter._id) return false;
    const result = await db.collection(collectionName).updateOne(
      { _id: new mongo.ObjectId(counter._id) },
      { $set: { id: counter.id } }
    );
    return result.matchedCount === 1;
  }

  // ============================================
  // LCCN NACO ENDPOINTS
  // ============================================

  /**
   * GET /lccnnaco - Get next NACO ID and increment
   */
  router.get('/lccnnaco', requireAuth, async (req, res) => {
    const nacoIdObj = getNacoIdObj();
    if (!nacoIdObj) {
      return res.status(500).json({ error: 'NACO ID not initialized' });
    }

    // Increment and return
    nacoIdObj.id++;
    res.json(nacoIdObj);

    // Update database
    try {
      await saveCounter(COLLECTIONS.LCCN_NACO, nacoIdObj);
    } catch (err) {
      console.error('Error updating lccnNACO:', err);
    }
  });

  /**
   * GET /lccnnaco/set/:set - Set NACO ID value
   * The next number handed out is this value + 1. Saved at once, so it holds across a restart.
   * Requires deploy authentication
   */
  router.get('/lccnnaco/set/:set', async (req, res) => {
    if (!hasDeployAuth(req)) {
      return res.set('WWW-Authenticate', 'Basic').status(401).send('Authentication required.');
    }

    const setTo = parseInt(req.params.set, 10);
    if (isNaN(setTo)) {
      return res.status(400).send('Invalid value');
    }

    const nacoIdObj = getNacoIdObj();
    if (!nacoIdObj) {
      return res.status(500).send('NACO ID not initialized');
    }
    nacoIdObj.id = setTo;

    try {
      if (!(await saveCounter(COLLECTIONS.LCCN_NACO, nacoIdObj))) {
        return res.status(500).send('Set to:' + setTo + ' in memory only: no lccnNACO document to save it to');
      }
    } catch (err) {
      console.error('Error updating lccnNACO:', err);
      return res.status(500).send('Set to:' + setTo + ' in memory only: saving it failed');
    }

    res.status(200).send('Set to:' + setTo);
  });

  // ============================================
  // MARVA 001 ENDPOINTS
  // ============================================

  /**
   * GET /marva001 - Get next MARVA001 ID and increment
   */
  router.get('/marva001', requireAuth, async (req, res) => {
    const marva001Obj = getMarva001Obj();
    if (!marva001Obj) {
      return res.status(500).json({ error: 'MARVA001 ID not initialized' });
    }

    // Year change handling. The number is a leading digit, the two-digit year and a seven-digit
    // serial, so the first request of a new year (by this server's clock) starts that year at
    // serial 0000000. A number already in a later year is left alone.
    const currentYear = String(new Date().getFullYear()).slice(-2);
    const recordYear = String(marva001Obj.id).slice(1, 3);

    if (recordYear < currentYear) {
      marva001Obj.id = Number(String(marva001Obj.id).slice(0, 1) + currentYear + '0000000');
    }

    // Format with prefix
    let number = 'in0' + marva001Obj.id;
    marva001Obj.id++;

    res.json({ marva001: number });

    // Update database
    try {
      await saveCounter(COLLECTIONS.MARVA_001, marva001Obj);
    } catch (err) {
      console.error('Error updating marva001:', err);
    }
  });

  /**
   * GET /marva001/set/:set - Set MARVA001 ID value
   * The next number handed out is this value itself. Saved at once, so it holds across a restart.
   * Requires deploy authentication
   */
  router.get('/marva001/set/:set', async (req, res) => {
    if (!hasDeployAuth(req)) {
      return res.set('WWW-Authenticate', 'Basic').status(401).send('Authentication required.');
    }

    const setTo = parseInt(req.params.set, 10);
    if (isNaN(setTo)) {
      return res.status(400).send('Invalid value');
    }

    const marva001Obj = getMarva001Obj();
    if (!marva001Obj) {
      return res.status(500).send('MARVA001 ID not initialized');
    }
    marva001Obj.id = setTo;

    try {
      if (!(await saveCounter(COLLECTIONS.MARVA_001, marva001Obj))) {
        return res.status(500).send('Set "marva001" to:' + setTo + ' in memory only: no marva001 document to save it to');
      }
    } catch (err) {
      console.error('Error updating marva001:', err);
      return res.status(500).send('Set "marva001" to:' + setTo + ' in memory only: saving it failed');
    }

    res.status(200).send('Set "marva001" to:' + setTo);
  });

  return router;
}

module.exports = { createIdsRoutes };
