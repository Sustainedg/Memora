<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, computed } from "vue";
import { CircleCheck, LoaderCircle, TriangleAlert } from "@lucide/vue";
import {
  installation as job,
  installing,
  pollingError,
  poll,
} from "./installation";
import {
  failureLabel,
  jobSummary,
  recoveryStatusLabels,
  stageLabel,
} from "./engineStatus";

const now = ref(Date.now());
let timer: number;
onMounted(() => {
  timer = window.setInterval(() => (now.value = Date.now()), 1000);
});
onBeforeUnmount(() => window.clearInterval(timer));
const elapsed = computed(() => {
  if (!job.value) return "";
  const seconds = Math.max(
    0,
    Math.floor(
      ((job.value.finished_at ? Date.parse(job.value.finished_at) : now.value) -
        Date.parse(job.value.started_at)) /
        1000,
    ),
  );
  return Math.floor(seconds / 60) + " 分 " + (seconds % 60) + " 秒";
});
const latest = computed(() => job.value?.events.at(-1));
const shownVersion = computed(() => {
  const current = job.value;
  if (!current) return "";
  if (current.status === "rolled_back") {
    return current.previous_version || current.version || current.target || "";
  }
  return current.version || current.target || "版本未记录";
});
const displayGuidance = computed(() => {
  const guidance = job.value?.recovery.guidance;
  if (!guidance) return "";
  return guidance.replaceAll("请重新提交", "请联系部署维护人员处理");
});
const latestStage = computed(() => {
  const current = job.value;
  if (!current) return "";
  if (current.status === "running") return stageLabel(current.stage);
  return stageLabel(current.failed_stage || current.stage);
});
</script>
<template>
  <div class="alert" v-if="pollingError" role="alert">
    暂时无法获取任务状态，正在重连；网络错误不代表任务失败或成功。
    <button @click="poll">重新获取状态</button>
  </div>
  <section
    class="job"
    v-if="job"
    :class="[job.status, { blocked: job.status === 'maintenance_blocked' }]"
  >
    <div class="row wrap" role="status">
      <LoaderCircle v-if="installing" class="spin" /><CircleCheck
        v-else-if="job.status === 'succeeded'"
      /><TriangleAlert v-else />
      <b>{{ jobSummary(job) }} · {{ shownVersion }}</b>
      <div class="spacer"></div>
      <small
        >{{ new Date(job.started_at).toLocaleString() }} · {{ elapsed }}</small
      >
    </div>
    <p class="stage-line">
      当前阶段<strong>{{ stageLabel(job.stage) }}</strong>
      <span v-if="job.failed_stage"
        >· 失败阶段<strong>{{ stageLabel(job.failed_stage) }}</strong></span
      >
    </p>
    <template v-if="installing">
      <progress
        v-if="latest?.total"
        aria-label="候选安装进度"
        :max="latest.total"
        :value="latest.completed"
      ></progress>
      <progress v-else aria-label="引擎切换中"></progress>
      <div class="row wrap">
        <strong>{{ latestStage }}</strong>
        <code v-if="latest?.package">{{ latest.package }}</code>
        <span v-if="latest?.total"
          >已写入 {{ latest.completed }} / {{ latest.total }} 个包</span
        >
      </div>
      <p>
        候选安装与能力验证期间不影响现有读写与已运行引擎；进入短切换窗口后会短暂暂停写入。
      </p>
      <p v-if="job.maintenance" role="alert">
        引擎切换维护窗口中：暂停与恢复点快照不一致的写入。
      </p>
    </template>
    <p v-if="job.status === 'failed'">
      {{ failureLabel(job.error) || "任务异常，请检查平台运行环境。" }}
      <template v-if="job.failed_stage"
        >失败阶段：{{ stageLabel(job.failed_stage) }}。</template
      >
      请联系部署维护人员处理后续同步。
    </p>
    <p v-if="job.status === 'rolled_back'" role="status">
      业务复验未通过，已停止新引擎并按恢复点自动恢复旧版本、配置、数据库和项目文件。
      {{ displayGuidance }}
      如仍无法继续，请联系部署维护人员。
    </p>
    <p v-if="job.status === 'maintenance_blocked'" role="alert">
      <strong>维护阻断</strong>：切换失败且无法完整恢复。
      {{ displayGuidance }}
      请保留恢复现场并联系部署维护人员。
    </p>
    <p v-if="job.status === 'interrupted'" role="status">
      平台服务已重启，任务在「{{
        stageLabel(job.interrupted_stage || job.failed_stage)
      }}」 阶段中断，未自动重放安装、切换或迁移。{{ displayGuidance
      }}<template v-if="!displayGuidance.includes('联系部署维护人员')">
        请联系部署维护人员处理。</template
      >
    </p>
    <p class="recovery-line">
      恢复点状态：{{
        recoveryStatusLabels[job.recovery.status] || job.recovery.status
      }}
      <span v-if="job.status === 'maintenance_blocked'">· 维护阻断中</span>
      <span v-else-if="job.maintenance && job.status === 'running'"
        >· 维护窗口中（写入已暂停）</span
      >
      <span v-else-if="job.maintenance">· 维护受限（状态待核实）</span>
    </p>
    <details v-if="job.events.length">
      <summary>最近的任务事件 · 共 {{ job.event_count }} 条</summary>
      <div
        class="event"
        v-for="(item, i) in job.events.slice().reverse()"
        :key="i"
      >
        <small>{{ new Date(item.at).toLocaleTimeString() }}</small>{{
          stageLabel(item.stage)
        }}
        <code v-if="item.package">{{ item.package }}</code>
        <small v-if="item.total">{{ item.completed }} / {{ item.total }}</small>
      </div>
    </details>
  </section>
</template>
<style scoped>
.job {
  margin: 10px 0 20px;
  background: #f1f8f4;
  border: 1px solid #dcebe2;
  color: #215e49;
  border-radius: 12px;
  padding: 17px 19px;
  overflow-wrap: anywhere;
}
.job.failed,
.job.interrupted,
.job.rolled_back,
.job.maintenance_blocked {
  background: #fff8ed;
  border-color: #efdec2;
  color: #915411;
}
.job.maintenance_blocked {
  background: #fff1f0;
  border-color: #f0c6c2;
  color: #8c2c22;
}
.job progress {
  display: block;
  width: 100%;
  accent-color: var(--green);
  height: 9px;
  margin: 13px 0;
}
.job p,
.job details {
  margin-top: 8px;
  font-size: 13px;
}
.stage-line strong {
  margin-left: 4px;
}
.job summary {
  cursor: pointer;
}
.event {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  padding: 7px 0;
  border-top: 1px solid #20373010;
}
code {
  overflow-wrap: anywhere;
  min-width: 0;
}
</style>
