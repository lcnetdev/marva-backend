/**
 * Route Aggregator
 *
 * Imports and configures all route modules.
 */

const { createAdminRoutes } = require('./admin');
const { createRecordsRoutes } = require('./records');
const { createTemplatesRoutes } = require('./templates');
const { createPrefsRoutes } = require('./prefs');
const { createErrorsRoutes } = require('./errors');
const { createIdsRoutes } = require('./ids');
const { createPublishingRoutes } = require('./publishing');
const { createProfilesRoutes } = require('./profiles');
const { createExternalRoutes } = require('./external');
const { createMarcRoutes } = require('./marc');
const { createLdpRoutes } = require('./ldp');
const { createAuthRoutes } = require('./auth');
const { createUsersRoutes } = require('./users');
const { createEventsRoutes } = require('./events');
const { createFolioRoutes } = require('./folio');
const { createLdPanelEnrichmentRoutes } = require('./ldPanelEnrichment');
const { createCipLookupRoutes } = require('./cipLookup');
const { createFeatureFlagRoutes } = require('./featureFlags');
const { createActivityStreamsRoutes } = require('./activityStreams');
const { createWorkflowsRoutes } = require('./workflows');
const { createRecordTrackerRoutes } = require('./recordTracker');

module.exports = {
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
};
