<script setup lang="ts">
import { ref, computed, watch, onMounted, onBeforeUnmount } from "vue";
import { Save, RotateCcw, Plug, Search } from "@lucide/vue";
import type { WorkspaceSettings, EmbeddingSettings } from "./api/contracts";
import { api, send } from "./api/client";
import { dirty, toast, go, user } from "./state";
import SharedMaintenance from "./admin/SharedMaintenance.vue";
const account = user.value?.id;
const shared = user.value?.shared_engine;
const setup = shared ? "admin/engine/setup/" : "setup/";
const groups = [
  "搜索与向量",
  "嵌入模型",
  "索引与同步",
  "笔记与文件",
  "环境与更新",
];
const labels: Record<string, [number, string]> = {
  semantic_vector_index: [0, "向量索引"],
  semantic_vector_k: [0, "向量召回数量"],
  semantic_min_similarity: [0, "最低相似度"],
  default_search_type: [0, "默认检索方式"],
  reranker_enabled: [0, "启用重排序"],
  reranker_provider: [0, "重排序服务"],
  reranker_model: [0, "重排序模型"],
  reranker_candidates: [0, "重排序候选数"],
  semantic_embedding_batch_size: [1, "嵌入批量大小"],
  semantic_embedding_request_concurrency: [1, "请求并发数"],
  semantic_embedding_timeout: [1, "超时（秒）"],
  semantic_embedding_sync_batch_size: [1, "同步批量大小"],
  index_changes: [2, "跟踪文件变化"],
  index_batch_size: [2, "索引批量大小"],
  index_parse_max_concurrent: [2, "解析并发上限"],
  index_entity_max_concurrent: [2, "实体处理并发上限"],
  index_delay: [2, "索引延迟（毫秒）"],
  index_metadata_update_max_concurrent: [2, "元数据更新并发上限"],
  index_batch_max_bytes: [2, "索引批次字节上限"],
  skip_initialization_sync: [2, "跳过启动时同步"],
  update_permalinks_on_move: [3, "移动文件后更新永久链接"],
  semantic_postgres_prepare_concurrency: [1, "PostgreSQL 向量预处理并发数"],
  reranker_max_document_chars: [0, "重排序文档字符上限"],
  reranker_timeout: [0, "重排序超时（秒）"],
  watch_project_reload_interval: [2, "项目重载间隔（秒）"],
  ensure_frontmatter_on_sync: [2, "同步时补全 Frontmatter"],
  date_order: [3, "日期顺序"],
  kebab_filenames: [3, "使用短横线命名文件"],
  write_note_overwrite_default: [3, "默认覆盖同名笔记"],
  read_only: [3, "引擎只读模式"],
  enable_posix_tools: [3, "启用 POSIX 工具"],
  enable_project_delete: [3, "允许引擎删除项目"],
  permalinks_include_project: [3, "永久链接包含项目名"],
  env: [4, "运行环境"],
  log_level: [4, "日志级别"],
  cli_output_style: [4, "终端输出样式"],
  auto_update: [4, "引擎自动更新"],
  update_check_interval: [4, "更新检查间隔（秒）"],
};
const rerank = ref(""),
  rerankKey = ref(""),
  clearRank = ref(false);
let initialBase = "";
const tab = ref(0),
  query = ref(""),
  config = ref<WorkspaceSettings>(),
  embedding = ref<EmbeddingSettings>(),
  key = ref(""),
  remove = ref(false),
  working = ref(false),
  error = ref("");
let initial = "",
  embeddingInitial = "",
  values: WorkspaceSettings["editable_settings"] = {};
const fields = computed(() =>
  Object.keys(config.value?.schema || {}).filter((k) =>
    query.value
      ? (k + (labels[k]?.[1] || ""))
          .toLowerCase()
          .includes(query.value.toLowerCase())
      : (labels[k]?.[0] ?? 4) === tab.value,
  ),
);
const modelVisible = computed(() =>
  query.value ? /模型|密钥|api|embedding/i.test(query.value) : tab.value === 1,
);
function model() {
  const m = embedding.value!;
  return {
    model: m.model,
    provider: m.provider,
    dimensions: m.dimensions || null,
    api_base: m.api_base || null,
    api_key: key.value || null,
    clear_api_key: remove.value,
  };
}
function state() {
  return JSON.stringify([
    config.value?.editable_settings,
    rerank.value,
    rerankKey.value,
    clearRank.value,
    embedding.value && model(),
  ]);
}
watch(
  [config, embedding, key, remove, rerank, rerankKey, clearRank],
  () => {
    dirty.value = !!initial && state() !== initial;
  },
  { deep: true, flush: "sync" },
);
let alive = true;
onBeforeUnmount(() => (alive = false));
async function load() {
  try {
    const [c, m] = await Promise.all([
      api<WorkspaceSettings>(setup + "config"),
      api<EmbeddingSettings>(setup + "embedding"),
    ]);
    if (!alive || account !== user.value?.id) return;
    config.value = c;
    initialBase = rerank.value = c.reranker_api_base || "";
    rerankKey.value = "";
    clearRank.value = false;
    embedding.value = m;
    values = { ...c.editable_settings };
    key.value = "";
    remove.value = false;
    initial = state();
    embeddingInitial = JSON.stringify(model());
    dirty.value = false;
    error.value = "";
  } catch (e) {
    if (alive && account === user.value?.id) error.value = (e as Error).message;
  }
}
onMounted(load);
async function submit(test = false) {
  if (!config.value || !embedding.value || working.value) return;
  working.value = true;
  error.value = "";
  try {
    if (test) {
      await send(setup + "embedding/test", "POST", model());
      if (alive) toast("模型连接成功");
      return;
    }
    const changes = Object.fromEntries(
      Object.entries(config.value.editable_settings).filter(
        ([k, v]) => values[k] !== v,
      ),
    );
    const changed = embeddingInitial !== JSON.stringify(model());
    if (
      changed &&
      !confirm(
        `将验证 ${model().model}（${model().dimensions || (model().provider === "fastembed" ? 384 : 1536)} 维）并重建${shared ? "全平台所有工作区的" : "此工作区所有"}活动项目的向量，包括 Agent 私有项目。维度变化会清除旧向量。重建期间索引搜索会暂停。远程模型会收到笔记内容，可能产生费用。继续吗？`,
      )
    )
      return;
    await send(setup + "settings", "PUT", {
      values: changes,
      embedding: changed ? { ...model(), rebuild: true } : undefined,
      reranker_api_base:
        rerank.value !== initialBase ? rerank.value : undefined,
      reranker_api_key: rerankKey.value || undefined,
      clear_reranker_key: clearRank.value,
    });
    if (!alive || account !== user.value?.id) return;
    if (changed) {
      dirty.value = false;
      toast("已提交验证，验证通过后保存设置并重建索引");
      await go(shared ? "engineSettings" : "sync");
    } else {
      await load();
      if (alive)
        toast(
          shared
            ? "共享设置已保存，部分参数需重启引擎生效"
            : "设置已写入工作区配置",
        );
    }
  } catch (e) {
    if (alive && account === user.value?.id) error.value = (e as Error).message;
  } finally {
    working.value = false;
  }
}
function reset() {
  if (config.value && confirm("将当前显示的参数恢复为默认值？保存后生效。"))
    for (const k of fields.value)
      config.value.editable_settings[k] = config.value.schema[k].default;
}
</script>
<template>
  <div class="row wrap">
    <h1>{{ shared ? "共享引擎设置" : "工作区设置" }}</h1>
    <div class="spacer"></div>
    <button v-if="dirty" @click="load" :disabled="working">放弃修改</button
    ><button class="primary" :disabled="working || !dirty" @click="submit()">
      <Save />保存修改
    </button>
  </div>
  <p>
    配置适用于{{ shared ? "全平台所有工作区的" : "工作区内的" }} Basic Memory
    引擎，部分修改需重启引擎生效。平台本地编辑器独立运行。
  </p>
  <SharedMaintenance v-if="shared && user?.is_admin" />
  <div class="alert" v-if="error">
    {{ error }}<button v-if="!config" @click="load">重试</button>
  </div>
  <template v-if="config && embedding">
    <div class="tabs wrap">
      <button
        v-for="(g, i) in groups"
        :key="g"
        :class="{ active: !query && tab === i }"
        @click="
          tab = i;
          query = '';
        "
      >
        {{ g }}
      </button>
    </div>
    <div class="row filters">
      <Search /><input
        type="search"
        v-model.trim="query"
        placeholder="搜索全部设置或参数名"
      /><button @click="reset" :disabled="!fields.length">
        <RotateCcw />重置当前参数
      </button>
    </div>
    <fieldset :disabled="working">
      <section class="panel settings" v-if="modelVisible">
        <div class="head">
          <h2>嵌入模型</h2>
          <button class="outline" @click="submit(true)">
            <Plug />测试连接
          </button>
        </div>
        <label
          >服务提供方<select v-model="embedding.provider">
            <option value="fastembed">fastembed</option>
            <option value="openai">openai</option>
          </select></label
        >
        <label
          >模型名称<input v-model.trim="embedding.model" maxlength="200"
        /></label>
        <label
          >向量维度<input
            type="number"
            v-model.number="embedding.dimensions"
            min="1"
            max="65536"
            placeholder="自动"
        /></label>
        <label
          >API 地址<input
            v-model.trim="embedding.api_base"
            placeholder="默认地址"
        /></label>
        <label
          >API 密钥<input
            type="password"
            autocomplete="new-password"
            :disabled="remove"
            v-model="key"
            :placeholder="
              embedding.key_saved ? '已保存，留空保持不变' : '可选'
            "
        /></label>
        <label v-if="embedding.key_saved"
          >清除已保存密钥<input type="checkbox" v-model="remove"
        /></label>
      </section>
      <section class="panel settings" v-if="fields.length">
        <div class="head">
          <h2>
            {{ query ? "匹配参数" : groups[tab] }}
            <small>{{ fields.length }} 项</small>
          </h2>
          <small>存储 · {{ config.database_backend }}</small>
        </div>
        <label v-for="k in fields" :key="k"
          ><div>
            {{ labels[k]?.[1] || k
            }}<small
              >{{ k }} {{ config.overrides.includes(k) ? "" : " · 平台建议值" }}
              {{ config.schema[k].bounds?.join(" – ") }}</small
            >
          </div>
          <select
            v-if="config.schema[k].choices.length"
            v-model="config.editable_settings[k]"
          >
            <option v-for="v in config.schema[k].choices" :key="v" :value="v">
              {{ v }}
            </option>
          </select>
          <input
            v-else-if="typeof config.schema[k].default === 'boolean'"
            type="checkbox"
            v-model="config.editable_settings[k]"
          />
          <input
            v-else-if="config.schema[k].bounds"
            type="number"
            :min="config.schema[k].bounds?.[0]"
            :max="config.schema[k].bounds?.[1]"
            :step="
              [
                'semantic_min_similarity',
                'semantic_embedding_timeout',
                'reranker_timeout',
              ].includes(k)
                ? 0.1
                : 1
            "
            v-model.number="config.editable_settings[k]"
          />
          <input v-else v-model="config.editable_settings[k]" maxlength="200" />
        </label>
      </section>
      <section
        v-if="query ? /重排序|rerank|密钥|api/i.test(query) : tab === 0"
        class="panel settings"
      >
        <div class="head"><h2>重排序连接</h2></div>
        <label
          >API 地址<input
            v-model.trim="rerank"
            placeholder="使用服务默认地址"
            maxlength="1000"
        /></label>
        <label
          >API 密钥<input
            type="password"
            autocomplete="new-password"
            :disabled="clearRank"
            v-model="rerankKey"
            :placeholder="
              config.reranker_api_key_configured
                ? '已保存，留空保持不变'
                : '可选'
            "
        /></label>
        <label v-if="config.reranker_api_key_configured"
          >清除重排序密钥<input type="checkbox" v-model="clearRank"
        /></label>
      </section>
      <p v-else-if="!fields.length && !modelVisible">未找到匹配设置</p>
    </fieldset>
  </template>
</template>
