/**
 * Express Application Configuration
 *
 * Sets up Express app with middleware and routes.
 * This is separated from server.js to enable testing.
 */

const express = require('express');
const cors = require('cors');
const { config } = require('./config');
const {
  createAdminRoutes,
  createRecordsRoutes,
  createTemplatesRoutes,
  createPrefsRoutes,
  createErrorsRoutes,
  createIdsRoutes,
  createPublishingRoutes,
  createProfilesRoutes,
  createExternalRoutes,
  createMarcRoutes,
  createLdpRoutes,
  createAuthRoutes,
  createUsersRoutes,
  createEventsRoutes,
  createFolioRoutes,
  createLdPanelEnrichmentRoutes,
  createCipLookupRoutes,
  createFeatureFlagRoutes,
  createActivityStreamsRoutes,
  createWorkflowsRoutes,
  createRecordTrackerRoutes
} = require('./routes');
const { optionalAuth } = require('./middleware/jwtAuth');
const { getStagingCache, getProductionCache } = require('./services/cacheService');

/**
 * Create and configure Express application
 * @param {object} options - Configuration options
 * @param {function} options.getDb - Function to get database instance
 * @param {object} options.mongo - MongoDB module (for ObjectID)
 * @param {function} options.getNacoIdObj - Function to get current NACO ID object
 * @param {function} options.setNacoIdObj - Function to set NACO ID object
 * @param {function} options.getMarva001Obj - Function to get current MARVA001 ID object
 * @param {function} options.setMarva001Obj - Function to set MARVA001 ID object
 * @param {object} options.editorVersion - Production editor version
 * @param {object} options.editorVersionStage - Staging editor version
 * @param {Array} options.postLog - Shared post log array
 * @returns {Express.Application} Configured Express app
 */
function createApp(options) {
  const app = express();

  const {
    getDb,
    mongo,
    getNacoIdObj,
    setNacoIdObj,
    getMarva001Obj,
    setMarva001Obj,
    editorVersion,
    editorVersionStage,
    postLog
  } = options;

  // ============================================
  // MIDDLEWARE
  // ============================================

  app.set('view engine', 'ejs');
  app.use(cors());
  app.use(express.json({ limit: '15mb' }));
  app.use(express.urlencoded({ extended: true, limit: '15mb' }));

  // ============================================
  // MOUNT ROUTES
  // ============================================

  // Auth routes (login, callback, logout, refresh, me)
  // Must be mounted BEFORE optionalAuth middleware so auth endpoints are accessible
  const authRouter = createAuthRoutes({ getDb });
  app.use('/', authRouter);

  // JWT optional auth — populates req.user if a valid Bearer token is present.
  // Does NOT block requests without a token (backward compatibility).
  app.use(optionalAuth);

  // Admin routes (version, status, cleanup, deploy, logs)
  // Store mutable version state
  let currentEditorVersion = editorVersion;
  let currentEditorVersionStage = editorVersionStage;
  let cleanupStatus = { running: false, lastRun: null, deleted: 0 };

  const adminRouter = createAdminRoutes({
    getEditorVersion: () => currentEditorVersion,
    getEditorVersionStage: () => currentEditorVersionStage,
    setEditorVersion: (ver) => { currentEditorVersion = ver; },
    setEditorVersionStage: (ver) => { currentEditorVersionStage = ver; },
    getPostLog: () => postLog,
    getStatus: () => 'ok',
    getCleanupStatus: () => cleanupStatus,
    startCleanup: () => {
      // TODO: Implement actual cleanup logic from cleanupService
      cleanupStatus = { running: true, lastRun: new Date().toISOString(), deleted: 0 };
    },
    getDb
  });
  app.use('/', adminRouter);

  // Feature flag routes (admin management + client /my-features)
  const featureFlagRouter = createFeatureFlagRoutes({ getDb });
  app.use('/', featureFlagRouter);

  // Activity Streams routes (public EMM feed of published records)
  const activityStreamsRouter = createActivityStreamsRoutes({ getDb });
  app.use('/', activityStreamsRouter);

  // Records routes (myrecords, allrecords, delete)
  const recordsRouter = createRecordsRoutes({
    getDb,
    mongo,
    getStagingCache,
    getProductionCache
  });
  app.use('/', recordsRouter);

  // Templates routes
  const templatesRouter = createTemplatesRoutes({
    getDb,
    mongo
  });
  app.use('/', templatesRouter);

  // User preferences routes
  const prefsRouter = createPrefsRoutes({
    getDb,
    mongo
  });
  app.use('/', prefsRouter);

  // Error reporting routes
  const errorsRouter = createErrorsRoutes({
    getDb,
    mongo
  });
  app.use('/', errorsRouter);

  // ID generation routes
  const idsRouter = createIdsRoutes({
    getDb,
    mongo,
    getNacoIdObj,
    setNacoIdObj,
    getMarva001Obj,
    setMarva001Obj
  });
  app.use('/', idsRouter);

  // Publishing routes (publish, nacostub, validate, copycat)
  const publishingRouter = createPublishingRoutes({
    postLog,
    getDb
  });
  app.use('/', publishingRouter);

  // Profiles routes
  const profilesRouter = createProfilesRoutes({
    getDb,
    mongo
  });
  app.use('/', profilesRouter);

  // External API routes (worldcat, lcap, related, history, status)
  const externalRouter = createExternalRoutes();
  app.use('/', externalRouter);

  // MARC preview routes
  const marcRouter = createMarcRoutes();
  app.use('/', marcRouter);

  // User management routes
  const usersRouter = createUsersRoutes({ getDb });
  app.use('/', usersRouter);

  // Event log routes
  const eventsRouter = createEventsRoutes({ getDb });
  app.use('/', eventsRouter);

  // FOLIO test routes
  const folioRouter = createFolioRoutes();
  app.use('/', folioRouter);

  // LD Panel Enrichment proxy routes
  const ldPanelEnrichmentRouter = createLdPanelEnrichmentRoutes();
  app.use('/', ldPanelEnrichmentRouter);

  // CIP lookup proxy routes (cip-lookup container)
  const cipLookupRouter = createCipLookupRoutes();
  app.use('/', cipLookupRouter);

  // Record tracker report page and its proxy (record-tracker container)
  const recordTrackerRouter = createRecordTrackerRoutes();
  app.use('/', recordTrackerRouter);

  // Workflows storage (definitions, sessions, preferences; per user)
  const workflowsRouter = createWorkflowsRoutes({ getDb });
  app.use('/', workflowsRouter);

  // LDP routes (api-staging, api-production)
  // Pass getDb as a function for lazy evaluation
  const ldpRouter = createLdpRoutes({
    getDb,
    cacheStaging: getStagingCache(),
    cacheProduction: getProductionCache()
  });
  app.use('/', ldpRouter);

  return app;
}

module.exports = { createApp };
