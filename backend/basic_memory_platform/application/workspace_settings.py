"""Workspace configuration validation rules and setting defaults."""

WORKSPACE_SETTING_DEFAULTS: dict[str, object] = {
    "env": "dev",
    "log_level": "INFO",
    "semantic_vector_index": "pgvector",
    "semantic_embedding_batch_size": 64,
    "semantic_embedding_request_concurrency": 4,
    "semantic_embedding_timeout": 30.0,
    "semantic_embedding_sync_batch_size": 100,
    "semantic_vector_k": 100,
    "semantic_min_similarity": 0.55,
    "default_search_type": "hybrid",
    "reranker_enabled": False,
    "reranker_provider": "fastembed",
    "reranker_model": "jinaai/jina-reranker-v1-tiny-en",
    "reranker_candidates": 20,
    "index_changes": True,
    "index_batch_size": 32,
    "index_parse_max_concurrent": 8,
    "index_entity_max_concurrent": 4,
    "index_delay": 1000,
    "index_metadata_update_max_concurrent": 4,
    "index_batch_max_bytes": 8388608,
    "reranker_max_document_chars": 2000,
    "reranker_timeout": 30.0,
    "update_permalinks_on_move": False,
    "skip_initialization_sync": False,
    "semantic_postgres_prepare_concurrency": 4,
    "watch_project_reload_interval": 300,
    "date_order": "YMD",
    "kebab_filenames": False,
    "write_note_overwrite_default": False,
    "read_only": False,
    "enable_posix_tools": False,
    "enable_project_delete": False,
    "ensure_frontmatter_on_sync": True,
    "permalinks_include_project": False,
    "cli_output_style": "rich",
    "auto_update": False,
    "update_check_interval": 86400,
}
WORKSPACE_SETTING_BOUNDS: dict[str, tuple[float, float]] = {
    "semantic_embedding_batch_size": (1, 4096),
    "semantic_embedding_request_concurrency": (1, 128),
    "semantic_embedding_timeout": (1, 600),
    "semantic_embedding_sync_batch_size": (1, 10000),
    "semantic_vector_k": (1, 1000),
    "semantic_min_similarity": (0, 1),
    "reranker_candidates": (1, 1000),
    "index_batch_size": (1, 10000),
    "index_parse_max_concurrent": (1, 128),
    "index_entity_max_concurrent": (1, 128),
    "index_delay": (1, 3600000),
    "index_metadata_update_max_concurrent": (1, 128),
    "index_batch_max_bytes": (1, 134217728),
    "reranker_max_document_chars": (0, 1000000),
    "reranker_timeout": (1, 600),
    "semantic_postgres_prepare_concurrency": (1, 16),
    "watch_project_reload_interval": (1, 3600),
    "update_check_interval": (60, 31536000),
}
WORKSPACE_SETTING_CHOICES: dict[str, set[str]] = {
    "env": {"dev", "user", "test"},
    "log_level": {"TRACE", "DEBUG", "INFO", "WARNING", "ERROR"},
    "semantic_vector_index": {"pgvector", "milvus"},
    "default_search_type": {"text", "vector", "hybrid"},
    "reranker_provider": {"fastembed", "openai", "litellm"},
    "date_order": {"YMD", "DMY", "MDY"},
    "cli_output_style": {"rich", "plain"},
}
WORKSPACE_SETTING_TEXT = {"reranker_model"}
WORKSPACE_SETTING_BOOLEANS = {
    key for key, value in WORKSPACE_SETTING_DEFAULTS.items() if isinstance(value, bool)
}


def validate_workspace_settings(values: dict[str, object]) -> dict[str, object]:
    """Return only supported, type-checked settings or raise ``ValueError``."""
    unknown = set(values) - WORKSPACE_SETTING_DEFAULTS.keys()
    if unknown:
        raise ValueError(f"Unsupported settings: {', '.join(sorted(unknown))}")

    clean: dict[str, object] = {}
    for key, value in values.items():
        if key in WORKSPACE_SETTING_BOOLEANS:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean")
        elif key in WORKSPACE_SETTING_CHOICES:
            if (
                not isinstance(value, str)
                or value not in WORKSPACE_SETTING_CHOICES[key]
            ):
                raise ValueError(f"Invalid value for {key}")
        elif key in WORKSPACE_SETTING_TEXT:
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise ValueError(
                    f"{key} must be a non-empty string under 200 characters"
                )
        else:
            low, high = WORKSPACE_SETTING_BOUNDS[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, (float, int))
                or (
                    type(WORKSPACE_SETTING_DEFAULTS[key]) is int
                    and not isinstance(value, int)
                )
                or not low <= value <= high
            ):
                raise ValueError(f"{key} must be between {low} and {high}")
        clean[key] = value
    return clean
