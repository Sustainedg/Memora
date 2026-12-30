import type {
  EngineCompatibilityRecord,
  EngineContext,
  EngineJob,
} from "./api/contracts";

export const SWITCH_STAGES = [
  "candidate_install",
  "capability_verification",
  "backup_verification",
  "stop_old_process",
  "switch",
  "business_verification",
  "completed",
  "rolled_back",
  "maintenance_blocked",
  "interrupted",
] as const;

export const stageLabels: Record<string, string> = {
  queued: "等待执行",
  candidate_install: "候选安装",
  capability_verification: "能力验证",
  backup_verification: "备份核验（生成可恢复点）",
  stop_old_process: "停止旧引擎进程",
  switch: "切换引擎指针",
  business_verification: "业务复验",
  completed: "完成",
  rolled_back: "自动恢复",
  maintenance_blocked: "维护阻断",
  interrupted: "已中断",
  checking: "核对可用版本",
  stopping: "停止旧引擎进程",
  environment: "准备独立 Python 环境",
  resolving: "解析依赖",
  preparing: "准备安装包",
  installing: "写入安装文件",
  verifying: "校验安装版本",
  rollback: "回滚恢复",
};

export const capabilityStatusLabels: Record<string, string> = {
  passed: "通过",
  failed: "失败",
  not_applicable: "不适用",
  unverified: "未验证",
};

export const recoveryStatusLabels: Record<string, string> = {
  not_required: "未需要回滚",
  verified: "恢复点已核验",
  restored: "已恢复到原版本",
  failed: "恢复失败",
  blocked: "恢复阻断",
};

export const failureLabels: Record<string, string> = {
  process_failed: "安装命令执行失败，请检查网络、磁盘空间和 Python 环境。",
  disk: "磁盘空间不足。",
  permission: "无法写入引擎目录，请检查权限或文件占用。",
  incompatible: "当前 Python 环境或软件源找不到兼容的包。",
  network: "下载依赖时网络连接失败。",
  timeout: "安装总耗时超出上限，请联系部署维护人员检查网络或镜像源。",
  idle_timeout:
    "下载或安装长时间无进展已自动中止，请联系部署维护人员检查网络或配置镜像源。",
  cancelled: "安装任务已手动取消，请联系部署维护人员处理后续同步。",
  version_locked: "引擎版本由当前平台版本锁定，不支持手动切换到其他版本。",
  version_incompatible:
    "当前引擎或持久指针版本高于平台锁定版本，已拒绝自动降级，请恢复兼容的镜像或备份。",
  index_offline: "无法获取发布列表，请联系部署维护人员检查网络后重试。",
  invalid_version: "目标版本不可用，请联系部署维护人员处理。",
  verification_failed: "安装完成后的版本校验失败。",
  runtime_selection_invalid: "活动引擎指针损坏或指向无效环境，已拒绝切换。",
  preflight_unverified: "候选版本未通过兼容预检，没有执行切换。",
  cross_version_unverified: "该升级组合的跨版本能力未验证，没有执行切换。",
  recovery_point_unavailable:
    "无法生成并核验可恢复点，已禁止执行有迁移风险的切换。",
  business_verification_failed: "切换后的业务复验失败。",
  restore_failed: "恢复原版本时未能完整恢复。",
  runtime_restore_invalid: "恢复后的原引擎选择无效。",
  restored_engine_unavailable: "恢复后的旧版本未能重新启动服务。",
  runtime_changed: "切换前检测到引擎指针发生变化，已中止切换。",
  candidate_invalid: "候选环境校验失败。",
  install_busy: "其他安装、预检、索引维护或平台升级任务正在进行。",
  index_busy: "索引维护或其他资源任务正在进行。",
  storage: "存储读写失败，请检查磁盘空间和权限。",
  internal: "任务出现意外错误，请检查平台日志。",
};

export function stageLabel(stage: string | null | undefined): string {
  if (!stage) return "—";
  return stageLabels[stage] || "处理中";
}

export function failureLabel(error: string | null | undefined): string {
  if (!error) return "";
  return failureLabels[error] || "任务异常，请检查平台运行环境。";
}

export function jobSummary(job: EngineJob | null): string {
  if (!job) return "";
  if (job.status === "running") return "切换进行中";
  if (job.status === "succeeded") return "切换完成";
  if (job.status === "rolled_back") return "业务复验失败，已自动恢复";
  if (job.status === "maintenance_blocked") return "维护阻断";
  if (job.status === "interrupted") return "任务已中断";
  if (job.error === "cancelled") return "任务已取消";
  return "切换失败";
}

export type CompatibilityLabel = "已验证" | "跨版本未验证" | "未验证";

function stableValue(value: unknown): string {
  if (Array.isArray(value)) return "[" + value.map(stableValue).join(",") + "]";
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return (
      "{" +
      Object.keys(record)
        .sort()
        .map((key) => JSON.stringify(key) + ":" + stableValue(record[key]))
        .join(",") +
      "}"
    );
  }
  return JSON.stringify(value);
}

export function contextMatches(
  record: EngineCompatibilityRecord,
  context: EngineContext | undefined,
): boolean {
  if (!context) return false;
  return (
    record.platform_version === context.platform_version &&
    record.mode === context.mode &&
    record.database === context.database &&
    record.os === context.os &&
    stableValue(record.feature_config) === stableValue(context.feature_config)
  );
}

export function verifiedCombination(
  record: EngineCompatibilityRecord,
): boolean {
  return (
    record.kind === "upgrade" &&
    record.cross_version === true &&
    record.verified === true &&
    !!record.source_version &&
    record.source_version !== record.target_version &&
    record.capabilities.length > 0 &&
    record.capabilities.every(
      (item) =>
        item.status === "passed" ||
        (item.status === "not_applicable" && !!item.reason),
    )
  );
}

export function compatibilityLabel(
  record: EngineCompatibilityRecord | undefined,
): CompatibilityLabel {
  if (!record) return "未验证";
  if (verifiedCombination(record)) return "已验证";
  if (
    record.kind === "upgrade" &&
    (!record.cross_version ||
      !record.source_version ||
      record.source_version === record.target_version)
  ) {
    return "跨版本未验证";
  }
  return "未验证";
}

export function matchingRecord(
  records: EngineCompatibilityRecord[],
  version: string,
  installedVersion: string | null,
  context: EngineContext | undefined,
): EngineCompatibilityRecord | undefined {
  for (let index = records.length - 1; index >= 0; index -= 1) {
    const record = records[index];
    if (!record || record.target_version !== version) continue;
    if (!contextMatches(record, context)) continue;
    if (installedVersion && version !== installedVersion) {
      if (
        record.kind === "upgrade" &&
        record.source_version === installedVersion
      ) {
        return record;
      }
      continue;
    }
    return record;
  }
  return undefined;
}

export function candidateLabel(
  version: string,
  installedVersion: string | null,
  records: EngineCompatibilityRecord[],
  context: EngineContext | undefined,
): CompatibilityLabel {
  if (!installedVersion) return "未验证";
  if (version === installedVersion) return "跨版本未验证";
  const record = matchingRecord(records, version, installedVersion, context);
  return compatibilityLabel(record);
}

export function environmentStatusLabel(status: string): string {
  if (status === "active") return "活动指针有效";
  if (status === "bundled") return "内置引擎已就绪";
  if (status === "legacy") return "兼容环境（未设置指针）";
  if (status === "missing") return "未安装引擎";
  if (status === "invalid_pointer") return "指针损坏";
  if (status === "invalid_environment") return "环境无效";
  return "未知状态";
}

export function recordKindLabel(kind: string): string {
  return kind === "upgrade" ? "升级" : "首次安装";
}
