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
