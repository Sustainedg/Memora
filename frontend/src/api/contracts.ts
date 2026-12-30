import type * as d3 from "d3";

export type GraphNode = d3.SimulationNodeDatum & {
  id: string;
  title: string;
  path: string;
  links: number;
};

export type Graph = {
  nodes: GraphNode[];
  edges: { source: string; target: string }[];
};

export type Project = {
  available?: boolean;
  id: string;
  name: string;
  is_default: boolean;
  created_at: string;
  state: string;
  visibility: string;
  revision: number;
};

export type VectorCounts = {
  total: number | null;
  ready: number | null;
  pending: number | null;
  available: boolean;
};

export type DashboardSummary = {
  sync_pending: boolean;
  previews: { path: string; preview: string; modified: number }[];
  notes: number;
  storage_bytes: number;
  vectors: VectorCounts;
  runtime: { running: boolean; reason?: string };
  project: Project;
  api_base: string;
};

export type EmbeddingSettings = {
  configured: boolean;
  provider: string;
  model: string;
  api_base?: string | null;
  dimensions?: number | null;
  key_saved: boolean;
};

export type WorkspaceSettings = Record<string, unknown> & {
  schema: Record<
    string,
    {
      default: string | number | boolean;
      bounds: [number, number] | null;
      choices: string[];
    }
  >;
  overrides: string[];
  reranker_api_base: string | null;
  reranker_api_key_configured: boolean;
  editable_settings: Record<string, string | number | boolean>;
};

export type Agent = {
  id: string;
  name: string;
  project_id: string;
  project_state: string;
  status: "active" | "disabled";
  credentials: {
    id: string;
    key_prefix: string;
    expires_at: string | null;
    last_used_at: string | null;
  }[];
};

export type WorkspaceStorageTask = {
  operation: "rename" | "reassociate";
  stage: "prepared" | "directory_moved" | "committed" | "blocked";
  retryable: boolean;
};

export type WorkspaceStorageEntry = {
  id: string;
  name: string;
  path: string;
  directory_status: "ready" | "missing" | "conflict";
  registration: "registered" | "unregistered" | "archived";
  is_default: boolean;
  archived: boolean;
  hint: string;
  task: WorkspaceStorageTask | null;
};

export type WorkspaceStorage = {
  user_id: string;
  sync_root: string;
  shared_engine: boolean;
  sync_pending: boolean;
  projects: WorkspaceStorageEntry[];
};

export type ReassociationCandidate = {
  candidate_id: string;
  name: string;
  expires_at: string;
};

export type ReassociationCandidates = {
  candidates: ReassociationCandidate[];
};

export type EngineCapabilityStatus =
  "passed" | "failed" | "not_applicable" | "unverified";

export type EngineCapability = {
  name: string;
  status: EngineCapabilityStatus;
  reason: string | null;
  evidence: Record<string, unknown>;
};

export type EngineCompatibilityRecord = {
  schema_version: number;
  id: string;
  platform_version: string;
  source_version: string | null;
  target_version: string;
  kind: "first_install" | "upgrade";
  mode: "isolated" | "shared";
  database: "sqlite" | "postgres";
  os: string;
  feature_config: Record<string, unknown>;
  cross_version: boolean;
  verified: boolean;
  created_at: string;
  capabilities: EngineCapability[];
  evidence: Record<string, unknown>;
};

export type EngineCompatibility = {
  records: EngineCompatibilityRecord[];
  invalid: boolean;
};

export type EngineEnvironmentStatus = {
  status:
    | "active"
    | "bundled"
    | "legacy"
    | "missing"
    | "invalid_pointer"
    | "invalid_environment";
  pointer_present: boolean;
  pointer_valid: boolean;
  legacy: boolean;
  bundled: boolean;
  environment_id: string | null;
  version: string | null;
  installed: boolean;
  warning: string | null;
  pinned_version: string;
  pointer_version: string | null;
  sync_required: boolean;
  version_incompatible: boolean;
};

export type EngineContext = {
  platform_version: string;
  mode: "isolated" | "shared" | string;
  database: "sqlite" | "postgres" | "unknown" | string;
  os: string;
  feature_config: Record<string, unknown>;
};

export type EngineStatus = {
  installed_version: string | null;
  pinned_version: string;
  sync_required: boolean;
  auto_sync_enabled: boolean;
  selection_error: string | null;
  environment: EngineEnvironmentStatus;
  maintenance: boolean;
  context: EngineContext;
  candidate_hint: string;
  job_id: string | null;
};

export type InstallationCatalog = {
  installed: boolean;
  version: string | null;
  latest_version: string | null;
  versions: string[];
  update_available: boolean;
  selection_error?: string | null;
};

export type EngineRecoveryState = {
  status: "not_required" | "verified" | "restored" | "failed" | "blocked";
  guidance: string | null;
  evidence: Record<string, unknown>;
};

export type EngineJobEvent = {
  at: string;
  stage: string;
  package: string;
  completed: number;
  total: number;
};

export type EngineJob = {
  id: string;
  action: "install" | "upgrade";
  target: string | null;
  idempotency_key: string | null;
  status:
    | "running"
    | "succeeded"
    | "failed"
    | "interrupted"
    | "rolled_back"
    | "maintenance_blocked";
  stage: string;
  failed_stage: string | null;
  interrupted_stage: string | null;
  started_at: string;
  finished_at: string | null;
  version: string | null;
  previous_version: string | null;
  candidate_version: string | null;
  candidate_environment_id: string | null;
  compatibility_record_id: string | null;
  pointer_switched: boolean;
  maintenance: boolean;
  recovery: EngineRecoveryState;
  error: string | null;
  event_count: number;
  events: EngineJobEvent[];
};
