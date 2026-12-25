<script setup lang="ts">
import { ref, onBeforeUnmount, watch, computed } from "vue";
import SharedMaintenance from "./SharedMaintenance.vue";
import InstallProgress from "../InstallProgress.vue";
import {
  installing,
  installation,
  submitting,
  submitInstall,
  pollingError,
} from "../installation";
import { Boxes, RefreshCw, Download, TriangleAlert } from "@lucide/vue";
import {
  api,
  engineStatusUrl,
  engineCompatibilityUrl,
  installationCatalogUrl,
} from "../api/client";
import type {
  EngineCompatibility,
  EngineCompatibilityRecord,
  EngineStatus,
  InstallationCatalog,
} from "../api/contracts";
import {
  candidateLabel,
  capabilityStatusLabels,
  compatibilityLabel,
  environmentStatusLabel,
  recordKindLabel,
  stageLabel,
} from "../engineStatus";
import { user } from "../state";

const status = ref<EngineStatus>();
const compatibility = ref<EngineCompatibility>();
const release = ref<InstallationCatalog>();
const target = ref("");
const statusLoading = ref(false);
const catalogLoading = ref(false);
const compatLoading = ref(false);
const statusError = ref("");
const catalogError = ref("");
const compatError = ref("");
const operation = ref("");
const actionError = ref("");
let statusTicket = 0;
let compatTicket = 0;
let catalogTicket = 0;
let statusController: AbortController | undefined;
let compatController: AbortController | undefined;
let catalogController: AbortController | undefined;

const installedVersion = computed(
  () =>
    status.value?.environment.version ||
    status.value?.installed_version ||
    null,
);
const environment = computed(() => status.value?.environment);
const maintenance = computed(
  () =>
    !!status.value?.maintenance ||
    !!installation.value?.maintenance ||
    installation.value?.status === "maintenance_blocked",
);
const retry = computed(
  () =>
    installation.value?.status === "failed" ||
    installation.value?.status === "interrupted" ||
    installation.value?.status === "rolled_back",
);
const options = computed(() => release.value?.versions ?? []);
const records = computed<EngineCompatibilityRecord[]>(() =>
  (compatibility.value?.records ?? []).slice().reverse(),
);
const blocked = computed(
  () =>
    !!operation.value ||
    installing.value ||
    submitting.value ||
    maintenance.value,
);
const submitDisabled = computed(
  () =>
    !target.value ||
    !release.value ||
    catalogLoading.value ||
    options.value.length === 0 ||
    statusLoading.value ||
    status.value === undefined ||
    blocked.value ||
    pollingError.value ||
    (target.value === installedVersion.value && !retry.value),
);
const targetLabel = computed(() =>
  target.value
    ? candidateLabel(
        target.value,
        installedVersion.value,
        compatibility.value?.records ?? [],
        status.value?.context,
      )
    : "",
);

function accountId() {
  return user.value?.id;
}

async function loadStatus() {
  const ticket = ++statusTicket;
  const account = accountId();
  statusController?.abort();
  statusController = new AbortController();
  statusLoading.value = true;
  statusError.value = "";
  try {
    const data = await api<EngineStatus>(engineStatusUrl, {
      signal: statusController.signal,
      cache: "no-store",
    });
    if (ticket === statusTicket && accountId() === account) status.value = data;
  } catch (e) {
    if (ticket === statusTicket && accountId() === account)
      statusError.value = (e as Error).message;
  } finally {
    if (ticket === statusTicket) statusLoading.value = false;
  }
}

async function loadCompatibility() {
  const ticket = ++compatTicket;
  const account = accountId();
  compatController?.abort();
  compatController = new AbortController();
  compatLoading.value = true;
  compatError.value = "";
  try {
    const data = await api<EngineCompatibility>(engineCompatibilityUrl, {
      signal: compatController.signal,
      cache: "no-store",
    });
    if (ticket === compatTicket && accountId() === account)
      compatibility.value = data;
  } catch (e) {
    if (ticket === compatTicket && accountId() === account)
      compatError.value = (e as Error).message;
  } finally {
    if (ticket === compatTicket) compatLoading.value = false;
  }
}

async function loadCatalog() {
  const ticket = ++catalogTicket;
  const account = accountId();
  catalogController?.abort();
  catalogController = new AbortController();
  catalogLoading.value = true;
  catalogError.value = "";
  try {
    const data = await api<InstallationCatalog>(installationCatalogUrl, {
      signal: catalogController.signal,
      cache: "no-store",
    });
    if (ticket !== catalogTicket || accountId() !== account) return;
    release.value = data;
    const list = data.versions ?? [];
    const preferred =
      installation.value?.status === "running"
        ? installation.value.target
        : target.value;
    target.value =
      preferred && list.includes(preferred) ? preferred : list[0] || "";
  } catch (e) {
    if (ticket === catalogTicket && accountId() === account)
      catalogError.value = (e as Error).message;
  } finally {
    if (ticket === catalogTicket) catalogLoading.value = false;
  }
}

async function refreshAll() {
  await Promise.all([loadStatus(), loadCompatibility()]);
}

watch(
  user,
  (account) => {
    statusController?.abort();
    compatController?.abort();
    catalogController?.abort();
    statusTicket++;
    compatTicket++;
    catalogTicket++;
    status.value = undefined;
    compatibility.value = undefined;
    release.value = undefined;
    target.value = "";
    statusError.value = "";
    catalogError.value = "";
    compatError.value = "";
    actionError.value = "";
    operation.value = "";
    if (account?.is_admin) {
      void refreshAll();
      void loadCatalog();
    }
  },
  { immediate: true, flush: "sync" },
);

watch(
  () => installation.value?.status,
  (current, prior) => {
    if (current === "running" && prior !== "running") {
      void loadStatus();
    } else if (prior === "running" && current && current !== "running") {
      void refreshAll();
    }
  },
);

watch(
  () => installation.value?.stage,
  (stage) => {
    if (stage === "backup_verification" || stage === "business_verification") {
      void loadCompatibility();
    }
  },
);

onBeforeUnmount(() => {
  statusController?.abort();
  compatController?.abort();
  catalogController?.abort();
  statusTicket++;
  compatTicket++;
  catalogTicket++;
});

async function run() {
  if (submitDisabled.value || !target.value) return;
  if (
    !confirm(
      "将为所有账户预检并受控切换 Basic Memory " +
        target.value +
        "。候选安装与预检期间不影响现有读写；进入短切换窗口后会短暂停止引擎并暂停写入，需要可验证恢复点；业务复验失败会自动恢复旧版本。请确认已有服务器备份，继续？",
    )
  )
    return;
  operation.value = "正在提交切换任务…";
  actionError.value = "";
  try {
    await submitInstall(target.value, !!installedVersion.value);
  } catch (e) {
    actionError.value = (e as Error).message;
  } finally {
    operation.value = "";
  }
}
</script>
<template>
  <h1>引擎管理</h1>
  <p>
    平台共用一个 Basic Memory
    安装版本。候选版本先在独立环境预检，通过后才在短切换窗口内原子切换，并保留可验证恢复点。
  </p>
  <div v-if="actionError || operation" class="alert" role="alert">
    {{ actionError || operation }}
  </div>
  <div v-if="maintenance" class="alert" role="alert">
    引擎切换维护窗口进行中：暂停与恢复点快照不一致的写入，新引擎启动与平台升级暂时被拒绝。
    {{ installation?.recovery.guidance }}
  </div>
  <section class="panel block">
    <div class="head">
      <h2><Boxes />Basic Memory 引擎</h2>
      <button
        class="outline"
        @click="loadCatalog"
        :disabled="catalogLoading || installing || submitting"
      >
        <RefreshCw :class="{ spin: catalogLoading }" />检查更新
      </button>
    </div>
    <div class="row wrap spread">
      <div>
        当前引擎版本
        <strong>{{
          statusError
            ? "读取失败"
            : statusLoading && !status
              ? "查询中"
              : installedVersion || "未安装"
        }}</strong>
      </div>
      <div>
        活动环境状态
        <strong>{{
          environment
            ? environmentStatusLabel(environment.status)
            : statusLoading
              ? "查询中"
              : "未知"
        }}</strong>
      </div>
      <div>
        最新可安装版本
        <strong>{{
          release?.latest_version ||
          (catalogLoading ? "查询中" : "点击检查更新")
        }}</strong>
      </div>
    </div>
    <div
      v-if="environment?.warning || status?.selection_error"
      class="alert"
      role="alert"
    >
      <TriangleAlert />
      {{
        environment?.warning ||
        "活动引擎指针无效，已拒绝启动引擎，请检查后重新选择版本。"
      }}
    </div>
    <div v-if="statusError" class="alert" role="alert">
      {{ statusError }}<button @click="refreshAll">重试</button>
    </div>
    <div v-if="compatError" class="alert" role="alert">
      {{ compatError }}<button @click="loadCompatibility">重试</button>
    </div>
    <InstallProgress />
    <div v-if="catalogError" class="alert" role="alert">
      {{ catalogError }}<button @click="loadCatalog">重试</button>
    </div>
    <p v-if="release && !release.versions.length">
      暂时无法获取 PyPI 版本列表，本地笔记仍可使用。
    </p>
    <p role="note">
      <strong>口径说明：</strong>PyPI 可安装列表 ≠
      已验证列表；仅表示可下载版本。
      只测单版本或未实测组合会标注「跨版本未验证」或「未验证」，不会标为通过跨版本验证。
    </p>
    <div v-if="user?.is_admin" class="row wrap">
      <label for="release">候选版本</label>
      <select
        id="release"
        v-model="target"
        :disabled="catalogLoading || blocked || options.length === 0"
        aria-label="候选版本"
      >
        <option v-if="options.length === 0" value="" disabled>
          {{ catalogLoading ? "正在获取版本…" : "暂无可用版本" }}
        </option>
        <option v-for="v in options" :key="v" :value="v">
          {{ v }}{{ v === release?.latest_version ? " · 最新" : ""
          }}{{ v === installedVersion ? " · 已安装" : "" }} ·
          {{
            candidateLabel(
              v,
              installedVersion,
              compatibility?.records ?? [],
              status?.context,
            )
          }}
        </option></select
      ><button class="primary" :disabled="submitDisabled" @click="run()">
        <Download />{{
          installing
            ? "切换进行中"
            : submitting
              ? "提交中"
              : retry && target === installedVersion
                ? "重新切换"
                : installedVersion
                  ? "受控切换版本"
                  : "预检并安装引擎"
        }}
      </button>
    </div>
    <p v-if="target" role="status">
      目标版本口径：<strong>{{ targetLabel }}</strong>
      <span v-if="installation?.status === 'running'">
        · 当前阶段：{{ stageLabel(installation.stage) }}
      </span>
    </p>
    <p v-else-if="!user?.is_admin">仅平台管理员可以安装或切换引擎版本。</p>
  </section>
  <section class="panel block">
    <div class="head">
      <h2>最近兼容预检记录</h2>
      <button
        class="outline"
        @click="loadCompatibility"
        :disabled="compatLoading"
      >
        <RefreshCw :class="{ spin: compatLoading }" />刷新
      </button>
    </div>
    <p>
      记录按平台版本、来源与目标版本、模式、数据库、操作系统和功能配置区分；能力失败或未验证不会被记作通过验证。
    </p>
    <div v-if="compatibility?.invalid" class="alert" role="alert">
      兼容记录损坏，已拒绝猜测记录内容，请检查存储后刷新。
    </div>
    <p v-else-if="compatLoading && !records.length">正在读取兼容记录…</p>
    <p v-else-if="!records.length">
      暂无兼容预检记录，所有候选组合均视为「未验证」。
    </p>
    <div v-else class="records">
      <article v-for="record in records" :key="record.id" class="record">
        <div class="row wrap spread">
          <strong>
            {{ recordKindLabel(record.kind) }} ·
            {{ record.source_version || "无" }} → {{ record.target_version }}
          </strong>
          <span class="badge">{{ compatibilityLabel(record) }}</span>
        </div>
        <p class="meta">
          平台 {{ record.platform_version }} · {{ record.mode }} ·
          {{ record.database }} · {{ record.os }} · 跨版本
          {{ record.cross_version ? "是" : "否" }} · 记录结果
          {{ record.verified ? "通过" : "未通过" }}
        </p>
        <p class="meta">
          功能配置：{{ JSON.stringify(record.feature_config) }} · 时间
          {{ new Date(record.created_at).toLocaleString() }}
        </p>
        <ul class="capabilities">
          <li v-for="capability in record.capabilities" :key="capability.name">
            {{ capability.name }}：
            {{ capabilityStatusLabels[capability.status] || capability.status }}
            <span v-if="capability.reason">（{{ capability.reason }}）</span>
          </li>
        </ul>
      </article>
    </div>
  </section>
  <SharedMaintenance v-if="user?.shared_engine && user.is_admin" />
</template>
<style scoped>
#release {
  min-width: 260px;
  max-width: 100%;
  color: #203730;
  background: white;
  flex-shrink: 0;
}
#release option {
  color: #203730;
  background: white;
}
.records {
  display: grid;
  gap: 10px;
}
.record {
  border: 1px solid #dcebe2;
  border-radius: 10px;
  padding: 12px 14px;
  background: #f8fbf9;
  overflow-wrap: anywhere;
}
.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  background: #e8f1ec;
  color: #215e49;
  font-size: 12px;
  font-weight: 600;
}
.meta {
  margin: 6px 0 0;
  font-size: 12px;
  opacity: 0.85;
}
.capabilities {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
}
</style>
