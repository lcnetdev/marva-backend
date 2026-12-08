/**
 * Centralized Configuration
 *
 * All environment variables and configuration settings in one place
 */

const config = {
  // Server
  port: parseInt(process.env.PORT, 10) || 5200,

  // MongoDB
  mongodb: {
    uri: process.env.MONGO_URI || 'mongodb://mongo:27017/',
    db: process.env.MONGO_DB || 'bfe2'
  },

  // MarkLogic - Production
  marklogic: {
    production: {
      user: process.env.MLUSER,
      pass: process.env.MLPASS,
      postUrl: process.env.PRODUCTIONPOSTURL,
      ccUrl: process.env.PRODUCTIONccURL,
      nacoStub: process.env.PRODUCTIONNACOSTUB
    },
    staging: {
      user: process.env.MLUSERSTAGE,
      pass: process.env.MLPASSSTAGE,
      postUrl: process.env.STAGINGPOSTURL,
      ccUrl: process.env.STAGGINGccURL,
      nacoStub: process.env.STAGINGNACOSTUB
    },
    validationUrl: process.env.VALIDATIONURL
  },

  // WorldCat
  worldcat: {
    clientId: process.env.WC_CLIENTID,
    secret: process.env.WC_SECRET,
    // Runtime token storage
    token: null,
    expires: null
  },

  // External services
  external: {
    lcapSync: process.env.LCAP_SYNC,
    recordHistory: process.env.RECORD_HISTORY
  },

  // Authentication passwords
  auth: {
    deployPw: process.env.DEPLOYPW?.replace(/"/g, ''),
    statsPw: process.env.STATSPW?.replace(/"/g, '')
  },

  // SAML Configuration
  saml: {
    entryPoint: process.env.SAML_ENTRY_POINT || '',
    issuer: process.env.SAML_ISSUER || '',
    callbackUrl: process.env.SAML_CALLBACK_URL || '',
    logoutUrl: process.env.SAML_LOGOUT_URL || '',
    logoutCallbackUrl: process.env.SAML_LOGOUT_CALLBACK_URL || '',
    idpCertPath: process.env.SAML_IDP_CERT_PATH || '',
    postLoginRedirect: process.env.POST_LOGIN_REDIRECT || '/marva/',
  },

  // JWT Configuration
  jwt: {
    secret: process.env.JWT_SECRET || 'CHANGE_ME_IN_PRODUCTION',
    expiry: process.env.JWT_EXPIRY || '1h',
    // Guest tokens (PUBLIC_GUEST_MODE) live longer so returning visitors
    // keep their guest identity and can still see their saved records.
    guestExpiry: process.env.GUEST_JWT_EXPIRY || '7d',
    refreshWindowMinutes: parseInt(process.env.JWT_REFRESH_WINDOW, 10) || 15,
  },

  // Feature flags
  features: {
    bfOrgMode: process.env.BFORGMODE === 'true' || process.env.BFORGMODE === '1',
    samlEnabled: process.env.SAML_ENABLED === 'true' || process.env.SAML_ENABLED === '1',
    devAuthBypass: process.env.DEV_AUTH_BYPASS === 'true' || process.env.DEV_AUTH_BYPASS === '1',
    samlDebug: process.env.SAML_DEBUG === 'true' || process.env.SAML_DEBUG === '1',
    // Public guest mode: /auth/login mints an anonymous guest JWT instead of
    // using SAML, so public demos (e.g. bibframe.org) work without SSO.
    // Pair with SAML_ENABLED=0.
    guestMode: process.env.PUBLIC_GUEST_MODE === 'true' || process.env.PUBLIC_GUEST_MODE === '1',
  },

  // ID generation defaults
  ids: {
    nacoStart: 2025700001,
    marva001Start: 1260000000
  },

  // LD Panel Enrichment (Tsundoku)
  ldPanelEnrichment: {
    url: process.env.LD_PANEL_ENRICHMENT_URL,
    apiKey: process.env.LD_PANEL_ENRICHMENT_API_KEY
  },

  // CIP lookup (cip-lookup container)
  cipLookup: {
    url: process.env.CIP_LOOKUP_URL || 'http://cip-lookup:8080',
    timeout: 90000 // ms; a lookup makes several OCLC and id.loc.gov calls
  },

  // Record tracker (record-tracker container). Off unless a URL is given,
  // e.g. RECORD_TRACKER_URL=http://record-tracker:8080
  recordTracker: {
    url: process.env.RECORD_TRACKER_URL || '',
    timeout: 20000, // ms; a post is converted to MARC before the tracker answers
    reportTimeout: 120000 // ms; a report over a long range of dates
  },

  // Cache settings
  cache: {
    worldcatTtl: 43200, // 12 hours in seconds
    ageLimitForAllRecords: 15 // days
  }
};

/**
 * Get MarkLogic config for environment
 * @param {string} env - 'production' or 'staging'
 * @returns {object} MarkLogic configuration
 */
function getMarkLogicConfig(env) {
  return env === 'production'
    ? config.marklogic.production
    : config.marklogic.staging;
}

/**
 * Create basic auth header value
 * @param {string} password - The password (used as both user and pass)
 * @returns {string} Base64 encoded auth string
 */
function createBasicAuthValue(password) {
  return Buffer.from(`${password}:${password}`).toString('base64');
}

/**
 * Check if request has valid deploy auth
 * @param {object} req - Express request
 * @returns {boolean} True if authorized
 */
function hasDeployAuth(req) {
  if (!req.headers.authorization || !config.auth.deployPw) {
    return false;
  }
  const correctLogin = createBasicAuthValue(config.auth.deployPw);
  return req.headers.authorization === `Basic ${correctLogin}`;
}

/**
 * Check if request has valid stats auth
 * @param {object} req - Express request
 * @returns {boolean} True if authorized
 */
function hasStatsAuth(req) {
  if (!req.headers.authorization || !config.auth.statsPw) {
    return false;
  }
  const correctLogin = createBasicAuthValue(config.auth.statsPw);
  return req.headers.authorization === `Basic ${correctLogin}`;
}

// Multi-domain SAML config — hostname -> SAML overrides
const { getDomainConfigs } = require('./domains');
const domainConfigs = getDomainConfigs();

module.exports = {
  config,
  domainConfigs,
  getMarkLogicConfig,
  createBasicAuthValue,
  hasDeployAuth,
  hasStatsAuth
};
