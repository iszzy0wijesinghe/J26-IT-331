// Shared UI navigation and component ownership contract.
// Adding a page here creates a visible local scaffold, NOT real authorization.
export const ADMIN_PAGES = [
  { id: 'overview', label: 'Overview', icon: '◫', group: 'Workspace' },
  { id: 'sites', label: 'Sites & zones', icon: '◎', group: 'Operations' },
  { id: 'devices', label: 'IoT devices', icon: '▦', group: 'Operations' },
  { id: 'monitoring', label: 'Sensor monitoring', icon: '⌁', group: 'Operations' },
  { id: 'forecasts', label: 'Forecast timelines', icon: '◔', group: 'Intelligence' },
  { id: 'models', label: 'ML experiments', icon: '◇', group: 'Intelligence' },
  { id: 'incidents', label: 'Incidents & modes', icon: '⚑', group: 'Intelligence' },
  { id: 'users', label: 'Users & permissions', icon: '♙', group: 'Administration' },
  { id: 'customers', label: 'Customers & properties', icon: '⌂', group: 'Administration' },
  { id: 'communications', label: 'SMS & email', icon: '✉', group: 'Administration' },
  { id: 'audit', label: 'Audit & system logs', icon: '▤', group: 'Administration' },
  { id: 'docs', label: 'Project documents', icon: '▣', group: 'Developer tools' },
];
export const CUSTOMER_PAGES = [
  { id: 'home', label: 'My overview', icon: '⌂', group: 'My workspace' },
  { id: 'predictions', label: 'Risk timelines', icon: '◔', group: 'My workspace' },
  { id: 'warnings', label: 'Warnings', icon: '⚑', group: 'My workspace' },
  { id: 'properties', label: 'My properties', icon: '◎', group: 'Account' },
  { id: 'profile', label: 'Profile & preferences', icon: '♙', group: 'Account' },
];
export const PAGE_META = {
  overview: ['System overview', 'Prototype readiness and research workstreams', 'Core'],
  sites: ['Sites & monitoring zones', 'Configured monitoring arms and site registration', 'Core'],
  devices: ['IoT device registry', 'UART pipes, LoRa hubs, backup pipes and sensor records', 'Core / IoT'],
  monitoring: ['Sensor monitoring', 'Measurements and availability with explicit source quality', 'Core / IoT'],
  forecasts: ['Future prediction timeline', 'C3 risk-first forecasts and sensor trajectories', 'C3'],
  models: ['AI/ML experiments & champions', 'Offline candidates, registry and safe release approvals', 'Core / MLOps'],
  incidents: ['Incidents & operating modes', 'Decision Engine owns safe commands and incident clearance', 'Core / C3'],
  users: ['Users & permissions', 'Role, resource and operation permissions enforced by backend', 'Core'],
  customers: ['Customers & registered properties', 'Surveyed property locations and verification lifecycle', 'Core'],
  communications: ['Messages & delivery', 'SMS/email queue, receipts and audit history', 'Core'],
  audit: ['Logs & audit evidence', 'Append-only operational and research provenance', 'Core'],
  docs: ['Project documentation', 'Browse versioned Markdown files directly from the repository', 'Core'],
  home: ['My property overview', 'Risk and site status associated with verified properties', 'Customer portal'],
  predictions: ['My forecast timelines', 'Only supported real forecasts, uncertainty and freshness', 'C3 / Customer portal'],
  warnings: ['Warning messages', 'Safety-reviewed incidents and delivered notifications', 'Core / Customer portal'],
  properties: ['Registered properties', 'Verified locations and requests for correction', 'Core / Customer portal'],
  profile: ['Profile & preferences', 'Verified contact details and notification settings', 'Core / Customer portal'],
};
