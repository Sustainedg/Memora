import type * as d3 from 'd3';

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
  state: string;
  visibility: string;
};

export type DashboardSummary = {
  notes: number;
  storage_bytes: number;
  vectors: { total: number; ready: number; pending: number };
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
  editable_settings: Record<string, unknown>;
};
