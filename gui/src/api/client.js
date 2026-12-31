/**
 * open bridge server API Client
 * All calls go through /api/v1 — in dev proxied via Vite, in prod served by FastAPI.
 */
import axios from 'axios'
import { notifyAuthTokenRefreshed } from '@/utils/authEvents'

const api = axios.create({
  baseURL: '/api/v1',
  timeout: 15000,
})

// ── Request: inject JWT ───────────────────────────────────────────────────
api.interceptors.request.use(config => {
  const token = localStorage.getItem('access_token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

// ── Response: auto-refresh or redirect on 401 ────────────────────────────
api.interceptors.response.use(
  res => res,
  async err => {
    const original = err.config
    // The installation has no owner (any more): the backend answers nothing but
    // its setup page, so there is no point retrying or redirecting to /login.
    // A full page load rebuilds the cached setup state on the way.
    if (err.response?.status === 503 && err.response?.data?.setup_required) {
      if (window.location.pathname !== '/setup') window.location.href = '/setup'
      return Promise.reject(err)
    }
    if (err.response?.status === 401 && !original._retry) {
      original._retry = true
      const refreshToken = localStorage.getItem('refresh_token')
      if (refreshToken) {
        try {
          const { data } = await axios.post('/api/v1/auth/refresh', { refresh_token: refreshToken })
          localStorage.setItem('access_token', data.access_token)
          localStorage.setItem('refresh_token', data.refresh_token)
          notifyAuthTokenRefreshed()
          original.headers.Authorization = `Bearer ${data.access_token}`
          return api(original)
        } catch {
          // Refresh failed — clear storage and redirect
        }
      }
      localStorage.removeItem('access_token')
      localStorage.removeItem('refresh_token')
      window.location.href = '/login'
    }
    return Promise.reject(err)
  }
)

export default api

// ── Auth ─────────────────────────────────────────────────────────────────
export const authApi = {
  login:          (username, password) => api.post('/auth/login', { username, password }),
  me:             ()                   => api.get('/auth/me'),
  changePassword: (current_password, new_password) =>
                    api.post('/auth/me/change-password', { current_password, new_password }),
  listUsers:      ()                   => api.get('/auth/users'),
  createUser:     (data)               => api.post('/auth/users', data),
  updateUser:     (username, data)     => api.patch(`/auth/users/${username}`, data),
  deleteUser:     (username)           => api.delete(`/auth/users/${username}`),
  setMqttPassword:    (username, password) => api.post(`/auth/users/${username}/mqtt-password`, { password }),
  deleteMqttPassword: (username)           => api.delete(`/auth/users/${username}/mqtt-password`),
  listApiKeys:    ()                   => api.get('/auth/apikeys'),
  createApiKey:   (name)               => api.post('/auth/apikeys', { name }),
  deleteApiKey:   (id)                 => api.delete(`/auth/apikeys/${id}`),
}

// ── DataPoints ────────────────────────────────────────────────────────────
export const dpApi = {
  list:          (page = 0, size = 50, sort = 'created_at', order = 'asc') => api.get('/datapoints/', { params: { page, size, sort, order } }),
  listAll: async () => {
    const size = 500
    const first = await api.get('/datapoints/', { params: { page: 0, size, sort: 'name', order: 'asc' } })
    const { items, pages } = first.data
    if (pages <= 1) return { data: { items } }
    const rest = await Promise.all(
      Array.from({ length: pages - 1 }, (_, i) =>
        api.get('/datapoints/', { params: { page: i + 1, size, sort: 'name', order: 'asc' } })
      )
    )
    return { data: { items: [...items, ...rest.flatMap(r => r.data.items)] } }
  },
  get:           (id)                           => api.get(`/datapoints/${id}`),
  create:        (data)                         => api.post('/datapoints/', data),
  duplicate:     (id, name)                     => api.post(`/datapoints/${id}/duplicate`, { name }, { timeout: 0 }),
  update:        (id, data)                     => api.patch(`/datapoints/${id}`, data),
  delete:        (id)                           => api.delete(`/datapoints/${id}`),
  value:         (id)                           => api.get(`/datapoints/${id}/value`),
  writeValue:    (id, value)                    => api.post(`/datapoints/${id}/value`, { value }),
  knxContext:    (id)                           => api.get(`/datapoints/${id}/knx-context`),
  tags:          ()                             => api.get('/datapoints/tags'),
  listBindings:  (id)                           => api.get(`/datapoints/${id}/bindings`),
  createBinding: (id, data)                     => api.post(`/datapoints/${id}/bindings`, data),
  updateBinding: (id, bindingId, data)          => api.patch(`/datapoints/${id}/bindings/${bindingId}`, data),
  deleteBinding: (id, bindingId)                => api.delete(`/datapoints/${id}/bindings/${bindingId}`),
}

// ── Search ────────────────────────────────────────────────────────────────
export const searchApi = {
  search: (params) => api.get('/search/', { params }),
}

// ── Adapters ──────────────────────────────────────────────────────────────
export const adapterApi = {
  // Typ-Routen (Schema-Abfragen)
  list:         ()                           => api.get('/adapters/'),
  schema:       (type)                       => api.get(`/adapters/${type}/schema`),
  bindingSchema:(type)                       => api.get(`/adapters/${type}/binding-schema`),
  knxDpts:      ()                           => api.get('/adapters/knx/dpts'),
  test:         (type, config)               => api.post(`/adapters/${type}/test`, { config }),
  getConfig:    (type)                       => api.get(`/adapters/${type}/config`),
  updateConfig: (type, config, enabled=true) => api.patch(`/adapters/${type}/config`, { config, enabled }),

  // Instanz-Routen (Multi-Instance, Phase 5)
  listInstances:   ()           => api.get('/adapters/instances'),
  createInstance:  (data)       => api.post('/adapters/instances', data),
  getInstance:     (id)         => api.get(`/adapters/instances/${id}`),
  updateInstance:  (id, data)   => api.patch(`/adapters/instances/${id}`, data),
  deleteInstance:  (id)         => api.delete(`/adapters/instances/${id}`),
  // Modbus TCP asks every unit ID of the bindings; the server spends up to 30 s on that.
  testInstance:       (id, config, unitId = null) =>
    api.post(`/adapters/instances/${id}/test`, { config, unit_id: unitId }, { timeout: 60000 }),
  scanModbusUnits:    (id, config, first, last, signal) =>
    api.post(`/adapters/instances/${id}/test`, { config, unit_scan: { first, last } }, { timeout: 60000, signal }),
  restartInstance:    (id)              => api.post(`/adapters/instances/${id}/restart`),
  migrateBindings:    (sourceId, targetInstanceId) =>
    api.post(`/adapters/instances/${sourceId}/bindings/migrate`, { target_instance_id: targetInstanceId }),
  mqttBrowseTopics:   (id, timeout = 5) => api.get(`/adapters/instances/${id}/mqtt/browse`, { params: { timeout }, timeout: (timeout + 3) * 1000 }),
  mqttSamplePayload:  (id, topic, timeout = 5) => api.get(`/adapters/instances/${id}/mqtt/sample`, { params: { topic, timeout }, timeout: (timeout + 3) * 1000 }),
  iobrokerBrowseStates: (id, q = '', limit = 50) => api.get(`/adapters/instances/${id}/iobroker/states`, { params: { q, limit } }),
  // browse_sensors() makes one owserver call per device/alias found (each bounded by the
  // instance's configured request_timeout, default 10s), so a bus with several devices can
  // easily exceed the client's default 15s timeout well before the backend itself would fail.
  onewireBrowseSensors: (id) => api.get(`/adapters/instances/${id}/onewire/browse`, { timeout: 60_000 }),
  onewireSetAlias:      (id, romId, label) => api.patch(`/adapters/instances/${id}/onewire/aliases`, { rom_id: romId, label }),
  iobrokerImportPreview: (id, data) => api.post(`/adapters/instances/${id}/iobroker/import-preview`, data),
  iobrokerImport:        (id, data) => api.post(`/adapters/instances/${id}/iobroker/import`, data),
  haProfiles:            ()         => api.get('/adapters/homeassistant/profiles'),
  haEntities:            (id, params = {}) => api.get(`/adapters/instances/${id}/homeassistant/entities`, { params }),
  haServices:            (id)       => api.get(`/adapters/instances/${id}/homeassistant/services`),
  haImportPreview:       (id, data) => api.post(`/adapters/instances/${id}/homeassistant/import-preview`, data),
  haImport:              (id, data) => api.post(`/adapters/instances/${id}/homeassistant/import`, data),
  httpApiExportProfile:  (id)       => api.get(`/adapters/instances/${id}/http-api/profile`),
  httpApiProfilePreview: (id, data) => api.post(`/adapters/instances/${id}/http-api/profile-preview`, data),
  httpApiApplyProfile:   (id, data) => api.post(`/adapters/instances/${id}/http-api/profile`, data),
  httpApiObjectsPreview: (id, data = {}) => api.post(`/adapters/instances/${id}/http-api/objects-preview`, data),
  httpApiCreateObjects:  (id, data) => api.post(`/adapters/instances/${id}/http-api/objects`, data),
  httpApiFixtures:       (id)       => api.get(`/adapters/instances/${id}/http-api/fixtures`),
  httpApiCatalog:        (id, refresh = false) => api.get(`/adapters/instances/${id}/http-api/catalog`, { params: refresh ? { refresh: true } : {} }),
  httpApiCatalogEntry:   (id, entryId) => api.get(`/adapters/instances/${id}/http-api/catalog-entry`, { params: { id: entryId } }),
  httpApiGlobalCatalog:       (refresh = false) => api.get('/adapters/http-api/catalog', { params: refresh ? { refresh: true } : {} }),
  httpApiGlobalCatalogEntry:  (entryId) => api.get('/adapters/http-api/catalog-entry', { params: { id: entryId } }),
  httpApiCatalogSettings:     ()     => api.get('/adapters/http-api/catalog-settings'),
  httpApiSaveCatalogSettings: (data) => api.put('/adapters/http-api/catalog-settings', data),
  getZsuHolidays:        (id, year = 0) => api.get(`/adapters/instances/${id}/holidays`, { params: year ? { year } : {} }),
  anwesenheitDatapoints:  (id)          => api.get(`/adapters/instances/${id}/anwesenheit/datapoints`),
  anwesenheitSyncBindings:(id, dpIds)  => api.post(`/adapters/instances/${id}/anwesenheit/sync-bindings`, { datapoint_ids: dpIds }),
  anwesenheitHealth:      (id)          => api.get(`/adapters/instances/${id}/anwesenheit/health`),
  webhookBindings:    (id)              => api.get(`/adapters/instances/${id}/webhook/bindings`),
  webhookRotateToken: (id, bindingId)   => api.post(`/adapters/instances/${id}/webhook/bindings/${bindingId}/rotate-token`),
  snmpWalk: (id, host, oid = '1.3.6.1.2.1', port = 161, maxResults = 50, timeout = 10, startOid = null) => {
    const params = { host, oid, port, max_results: maxResults, timeout }
    if (startOid) params.start_oid = startOid
    return api.get(`/adapters/instances/${id}/snmp/walk`, { params, timeout: (timeout + 5) * 1000 })
  },
}

// ── KNX Keyfile ───────────────────────────────────────────────────────────
export const knxKeyfileApi = {
  scan:   (params = {}) => api.get('/knx/scan', { params, timeout: ((params.timeout ?? 4) + 3) * 1000 }),
  upload: (formData)    => api.post('/knx/keyfile', formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
  delete: (fileId)      => api.delete(`/knx/keyfile/${fileId}`),
}

// ── KNX health and bus diagnostics (#1474) ──────────────────────────────────
export const knxHealthApi = {
  listDevices:     ()               => api.get('/knx/health/devices'),
  getDevice:       (pa)             => api.get(`/knx/health/devices/${encodeURIComponent(pa)}`),
  setMonitoring:   (pa, data)       => api.put(`/knx/health/devices/${encodeURIComponent(pa)}/monitoring`, data),
  check:           (pa)             => api.post(`/knx/health/devices/${encodeURIComponent(pa)}/check`, {}, { timeout: 60_000 }),
  // Group addresses travel as `ga=…&ga=…` (FastAPI list query), never in the path: they contain slashes.
  groupAddresses:  (gas = [])       => api.get('/knx/health/group-addresses', { params: { ga: gas }, paramsSerializer: { indexes: null } }),
  setGaMonitoring: (data)           => api.put('/knx/health/group-addresses/monitoring', data),
  checkGa:         (ga)             => api.post('/knx/health/group-addresses/check', { group_address: ga }, { timeout: 60_000 }),
  unknownSources:  ()               => api.get('/knx/health/unknown-sources'),
  instances:       ()               => api.get('/knx/health/instances'),
  history:         (id, minutes)    => api.get(`/knx/health/instances/${encodeURIComponent(id)}/history`, { params: { minutes } }),
  setSettings:     (id, data)       => api.put(`/knx/health/instances/${encodeURIComponent(id)}/settings`, data),
  events:          (params = {})    => api.get('/knx/health/events', { params }),
}

// ── KNX Project Import ────────────────────────────────────────────────────
export const knxprojApi = {
  import:  (formData, params = {}) => api.post('/knxproj/import', formData, { headers: { 'Content-Type': 'multipart/form-data' }, params, timeout: 300_000 }),
  listGA:  (params)   => api.get('/knxproj/group-addresses', { params }),
  listDevices: (params) => api.get('/knxproj/devices', { params }),
  getDevice: (pa)      => api.get(`/knxproj/devices/${encodeURIComponent(pa)}`),
  getDeviceDatapoints: (pa) => api.get(`/knxproj/devices/${encodeURIComponent(pa)}/datapoints`),
  setDeviceHierarchyLinks: (pa, data) => api.put(`/knxproj/devices/${encodeURIComponent(pa)}/hierarchy-links`, data),
  listGaDevices: (ga, params) => api.get(`/knxproj/group-addresses/${encodeURIComponent(ga)}/devices`, { params }),
  clearGA: ()         => api.delete('/knxproj/group-addresses'),
}

// ── Hierarchy Manager ─────────────────────────────────────────────────────
export const hierarchyApi = {
  // Trees
  listTrees:    ()              => api.get('/hierarchy/trees'),
  createTree:   (data)          => api.post('/hierarchy/trees', data),
  updateTree:   (id, data)      => api.put(`/hierarchy/trees/${id}`, data),
  deleteTree:   (id)            => api.delete(`/hierarchy/trees/${id}`),

  // Nodes
  getTreeNodes: (treeId)        => api.get(`/hierarchy/trees/${treeId}/nodes`),
  createNode:   (data)          => api.post('/hierarchy/nodes', data),
  updateNode:   (id, data)      => api.put(`/hierarchy/nodes/${id}`, data),
  moveNode:     (id, data)      => api.put(`/hierarchy/nodes/${id}/move`, data),
  deleteNode:   (id)            => api.delete(`/hierarchy/nodes/${id}`),

  // Links
  getNodeDatapoints:  (nodeId)  => api.get(`/hierarchy/nodes/${nodeId}/datapoints`),
  getDatapointNodes:  (dpId)    => api.get(`/hierarchy/datapoints/${dpId}/nodes`),
  createLink:   (data)          => api.post('/hierarchy/links', data),
  deleteLink:   (nodeId, dpId)  => api.delete('/hierarchy/links', { params: { node_id: nodeId, datapoint_id: dpId } }),

  // Logic-graph links (#1217) — purely organizational, no authz inheritance
  getNodeLogicGraphs:   (nodeId)     => api.get(`/hierarchy/nodes/${nodeId}/logic-graphs`),
  getLogicGraphNodes:   (graphId)    => api.get(`/hierarchy/logic-graphs/${graphId}/nodes`),
  createLogicGraphLink: (data)       => api.post('/hierarchy/logic-graph-links', data),
  deleteLogicGraphLink: (nodeId, graphId) => api.delete('/hierarchy/logic-graph-links', { params: { node_id: nodeId, graph_id: graphId } }),
  // By link_id rather than node_id+graph_id — used by the "open graph" picker
  // (GraphPickerModal), which already has link_id per row from browse() and
  // would otherwise have to resolve the node_id of whichever level it is
  // currently showing (a tree's own root included).
  deleteLogicGraphLinkById: (linkId) => api.delete(`/hierarchy/logic-graph-links/${linkId}`),

  // Drill-down navigation for the Logic editor's "open" popup (#1217)
  browse: (params = {}) => api.get('/hierarchy/browse', { params }),

  // Node search (for DP detail view)
  searchNodes:   (q = '', limit = 30) => api.get('/hierarchy/nodes/search', { params: { q, limit } }),

  // ETS import
  importFromEts: (data)         => api.post('/hierarchy/import-from-ets', data),
}

// ── System ────────────────────────────────────────────────────────────────
export const systemApi = {
  health:    () => axios.get('/api/v1/system/health'),  // no auth
  adapters:  () => api.get('/system/adapters'),
  datatypes: () => api.get('/system/datatypes'),
}

// ── App Settings ──────────────────────────────────────────────────────────
export const settingsApi = {
  get:    ()     => api.get('/system/settings'),
  update: (data) => api.put('/system/settings', data),
  displaySettings: () => api.get('/system/display-settings'),
}

// ── Visu device profiles ───────────────────────────────────────────────────
export const visuDevicesApi = {
  list:   ()        => api.get('/system/visu-devices'),
  update: (devices) => api.put('/system/visu-devices', { devices }),
  // Visu pages for the start-page selector; an admin sees the whole tree.
  pages:  ()        => api.get('/visu/tree'),
}

export const einkDisplaysApi = {
  get: () => api.get('/system/eink-displays'),
  update: (data) => api.put('/system/eink-displays', data),
}

// ── Visu alarms ────────────────────────────────────────────────────────────
export const visuAlarmsApi = {
  list:   ()       => api.get('/system/visu-alarms'),
  update: (alarms) => api.put('/system/visu-alarms', { alarms }),
}

// ── Update Check (#1370) ──────────────────────────────────────────────────
export const updatesApi = {
  status:       ()        => api.get('/system/update-status'),
  releaseNotes: ()        => api.get('/system/update-status/release-notes'),
  check:        ()        => api.post('/system/update-status/check'),
  setChannel:   (channel) => api.put('/system/update-channel', { channel }),
}

// ── Telemetry, opt-in usage statistics (#1235) ────────────────────────────
export const telemetryApi = {
  status:      ()                => api.get('/system/telemetry'),
  saveConsent: (basic, features) => api.put('/system/telemetry', { basic_consent: basic, features_consent: features }),
  preview:     (features)        => api.get('/system/telemetry/preview', { params: { features } }),
  resetId:     ()                => api.post('/system/telemetry/reset-id'),
  promptSeen:  ()                => api.post('/system/telemetry/prompt-seen'),
}

// ── History Settings ───────────────────────────────────────────────────────
export const historySettingsApi = {
  get:    ()     => api.get('/system/history/settings'),
  update: (data) => api.put('/system/history/settings', data),
  test:   (data) => api.post('/system/history/test', data),
}

// ── History ───────────────────────────────────────────────────────────────
export const historyApi = {
  query:     (id, params) => api.get(`/history/${id}`, { params }),
  aggregate: (id, params) => api.get(`/history/${id}/aggregate`, { params }),
}

// ── Log Buffer ────────────────────────────────────────────────────────────
export const logsApi = {
  list:     (params) => api.get('/system/logs', { params }),
  getLevel: ()       => api.get('/system/log-level'),
  setLevel: (level)  => api.put('/system/log-level', { level }),
}

// ── Support Diagnostics ──────────────────────────────────────────────────
export const supportApi = {
  categories:      ()       => api.get('/support/categories'),
  createPackage:   ()       => api.post('/support/package', null, { timeout: 120_000 }),
  getDebugStatus:  ()       => api.get('/support/debug-log'),
  enableDebugLog:  (data)   => api.post('/support/debug-log', data),
  disableDebugLog: ()       => api.delete('/support/debug-log'),
}

// ── Security ─────────────────────────────────────────────────────────────
export const securityApi = {
  listUrlTargets:  ()       => api.get('/security/url-target-allowlist'),
  addUrlTarget:    (data)   => api.post('/security/url-target-allowlist', data),
  deleteUrlTarget: (target) => api.delete('/security/url-target-allowlist', { params: { target } }),
  checkUrlTarget:  (data)   => api.post('/security/url-target-check', data),
}

// ── RingBuffer ────────────────────────────────────────────────────────────
export const ringbufferApi = {
  query:  (params)                  => api.get('/ringbuffer/', { params }),
  queryV2:(body)                    => api.post('/ringbuffer/query', body),
  exportCsv: (body)                 => api.post('/ringbuffer/export/csv', body, { responseType: 'blob' }),
  stats:  ()                        => api.get('/ringbuffer/stats'),
  config: (body)                    => api.post('/ringbuffer/config', body),
  listFiltersets: ()                => api.get('/ringbuffer/filtersets'),
  getFilterset: (id)                => api.get(`/ringbuffer/filtersets/${id}`),
  createFilterset: (body)           => api.post('/ringbuffer/filtersets', body),
  updateFilterset: (id, body)       => api.put(`/ringbuffer/filtersets/${id}`, body),
  deleteFilterset: (id)             => api.delete(`/ringbuffer/filtersets/${id}`),
  cloneFilterset: (id, name = null) => api.post(`/ringbuffer/filtersets/${id}/clone`, name ? { name } : {}),
  queryFilterset: (id)              => api.post(`/ringbuffer/filtersets/${id}/query`, {}),
  // #431 — flat filterset schema, multi-active topbar
  patchFiltersetTopbar: (id, body)  => api.patch(`/ringbuffer/filtersets/${id}/topbar`, body),
  patchFiltersetOrder: (items)      => api.patch('/ringbuffer/filtersets/order', { items }),
  queryMultiFiltersets: (body)      => api.post('/ringbuffer/filtersets/query', body),
  // #427 — multi-set CSV/TSV export + persisted format defaults
  exportMultiCsv: (body)            => api.post('/ringbuffer/filtersets/export/csv', body, { responseType: 'blob' }),
  countExportRows: (body)           => api.post('/ringbuffer/filtersets/export/count', body),
  getExportSettings: ()             => api.get('/ringbuffer/export/settings'),
  putExportSettings: (body)         => api.put('/ringbuffer/export/settings', body),
  // #966 — Migrations-Assistent für den Legacy-Altbestand (admin-only)
  migrationStatus:   ()             => api.get('/ringbuffer/migration'),
  migrationDecision: (decision)     => api.post('/ringbuffer/migration/decision', { decision }),
  migrationStart:    ()             => api.post('/ringbuffer/migration/start'),
}

// ── Message Archives ─────────────────────────────────────────────────────
export const messageArchivesApi = {
  list: () => api.get('/message-archives'),
  create: (body) => api.post('/message-archives', body),
  update: (id, body) => api.patch(`/message-archives/${id}`, body),
  delete: (id, confirm = false) => api.delete(`/message-archives/${id}`, { params: { confirm } }),
  clear: (id, confirm = false) => api.post(`/message-archives/${id}/clear`, null, { params: { confirm } }),
  integrityCheck: () => api.post('/message-archives/integrity-check'),
  entries: (params) => api.get('/message-archives/entries', { params }),
  export: (id, format = 'jsonl') => api.get(`/message-archives/${id}/export`, { params: { format }, responseType: 'blob' }),
  exportDb: () => api.get('/message-archives/export/db', { responseType: 'blob' }),
  importDb: (file) => {
    const fd = new FormData(); fd.append('file', file)
    return api.post('/message-archives/import/db', fd, { headers: { 'Content-Type': 'multipart/form-data' } })
  },
}

// ── Config Import/Export ──────────────────────────────────────────────────
export const configApi = {
  export:          ()     => api.get('/config/export'),
  exportDb:        ()     => api.get('/config/export/db', { responseType: 'blob' }),
  import:          (data) => api.post('/config/import', data),
  importDb:        (file) => {
    const fd = new FormData(); fd.append('file', file)
    return api.post('/config/import/db', fd, { headers: { 'Content-Type': 'multipart/form-data' } })
  },
  reset:           ()     => api.delete('/config/reset'),
  resetBindings:   ()     => api.delete('/config/reset/bindings'),
  resetDatapoints: ()     => api.delete('/config/reset/datapoints'),
  resetLogic:      ()     => api.delete('/config/reset/logic'),
  resetAdapters:   ()     => api.delete('/config/reset/adapters'),
}

// ── Autobackup ────────────────────────────────────────────────────────────
export const autobackupApi = {
  getConfig:    ()           => api.get('/config/autobackup/config'),
  setConfig:    (cfg)        => api.put('/config/autobackup/config', cfg),
  list:         ()           => api.get('/config/autobackup/list'),
  runNow:       ()           => api.post('/config/autobackup/run'),
  restore:      (name)       => api.post(`/config/autobackup/restore/${name}`),
  delete:       (name)       => api.delete(`/config/autobackup/${name}`),
}

// ── Icons Library ─────────────────────────────────────────────────────────
export const iconsApi = {
  list:           ()                       => api.get('/icons/'),
  import:         (formData)               => api.post('/icons/import', formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
  get:            (name)                   => api.get(`/icons/${name}`, { responseType: 'text' }),
  delete:         (names)                  => api.delete('/icons/', { data: { names } }),
  export:         (names = [])             => api.post('/icons/export', { names }, { responseType: 'blob' }),
  importFa:       (data)                   => api.post('/icons/fontawesome', data),
  importKnxuf:    ()                       => api.post('/icons/knxuf'),
  getSettings:    ()                       => api.get('/icons/settings'),
  saveSettings:   (data)                   => api.put('/icons/settings', data),
}

// ── Nav Links ─────────────────────────────────────────────────────────────
export const navLinksApi = {
  list:   ()          => api.get('/system/nav-links'),
  create: (data)      => api.post('/system/nav-links', data),
  update: (id, data)  => api.patch(`/system/nav-links/${id}`, data),
  delete: (id)        => api.delete(`/system/nav-links/${id}`),
}

// ── Logic Engine ──────────────────────────────────────────────────────────
export const logicApi = {
  nodeTypes:        ()           => api.get('/logic/node-types'),
  listGraphs:       ()           => api.get('/logic/graphs'),
  createGraph:      (data)       => api.post('/logic/graphs', data),
  importGraph:      (data)       => api.post('/logic/graphs/import', data),
  getGraph:         (id)         => api.get(`/logic/graphs/${id}`),
  saveGraph:        (id, data)   => api.put(`/logic/graphs/${id}`, data),
  patchGraph:       (id, data)   => api.patch(`/logic/graphs/${id}`, data),
  deleteGraph:      (id)         => api.delete(`/logic/graphs/${id}`),
  runGraph:         (id, data = {}) => api.post(`/logic/graphs/${id}/run`, data),
  duplicateGraph:   (id, name)   => api.post(`/logic/graphs/${id}/duplicate`, name ? { name } : {}),
  exportGraph:      (id)         => api.get(`/logic/graphs/${id}/export`),
  datapointUsages:  (dpId)       => api.get(`/logic/datapoint/${dpId}/usages`),
  validateCron:     (expression) => api.post('/logic/cron/validate', { expression }),
}

// ── Help site (#896) ─────────────────────────────────────────────────────
// Served by FastAPI at /help, outside /api/v1 — no JWT needed (static, public
// content) — so this bypasses the scoped `api` instance and its auth
// interceptors, same as the raw axios.post(...) used for token refresh above.
export const helpApi = {
  index: () => axios.get('/help/help-index.json'),
}

// ── First-run setup (#1229) ──────────────────────────────────────────────
// Plain axios, not the `api` instance: these run before any token exists, and
// the 401 interceptor's redirect to /login would fight the setup guard.
//
// Bare axios has no timeout, unlike the `api` instance above. The router guard
// awaits the status call before it resolves *any* route, so a request that is
// accepted but never answered — a stalled proxy, a half-open connection —
// would leave the app on a blank page for good. A short bound sends the user
// on to the normal login flow instead; the claim itself gets the same 15s the
// authenticated instance uses.
const SETUP_STATUS_TIMEOUT_MS = 8000
const SETUP_CLAIM_TIMEOUT_MS = 15000

export const setupApi = {
  status:      ()                   => axios.get('/api/v1/setup/status', { timeout: SETUP_STATUS_TIMEOUT_MS }),
  createOwner: (username, password) =>
                                       axios.post('/api/v1/setup/owner', { username, password }, { timeout: SETUP_CLAIM_TIMEOUT_MS }),
}
