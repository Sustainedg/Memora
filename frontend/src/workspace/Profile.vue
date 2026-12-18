<script setup lang="ts">
import { inject, watch, ref, onBeforeUnmount } from "vue";
import { Camera } from "@lucide/vue";
import { send, ApiError } from "../api/client";
import { dirty, toast, user } from "../state";
import { profileKey, cropAvatar, type AccountProfile } from "./profile";
import Avatar from "./Avatar.vue";
const { data, error, load, loading } = inject(profileKey)!;
const draft = ref<AccountProfile>(),
  saving = ref(false),
  processing = ref(false),
  problem = ref(""),
  conflict = ref(false),
  fileInput = ref<HTMLInputElement>();
let alive = true;
onBeforeUnmount(() => (alive = false));
watch(
  data,
  (p) => {
    draft.value = p ? { ...p } : undefined;
    dirty.value = false;
    problem.value = "";
    conflict.value = false;
  },
  { immediate: true, flush: "sync" },
);
watch(
  draft,
  (p) => {
    const initial = data.value;
    dirty.value =
      !!p &&
      !!initial &&
      (p.display_name !== initial.display_name ||
        p.bio !== initial.bio ||
        p.avatar_rgba !== initial.avatar_rgba);
  },
  { deep: true, flush: "sync" },
);
async function preview() {
  const input = fileInput.value,
    file = input?.files?.[0];
  if (!input || !file || !draft.value || processing.value || saving.value)
    return;
  input.value = "";
  processing.value = true;
  problem.value = "";
  try {
    const pixels = await cropAvatar(file);
    if (alive) draft.value.avatar_rgba = pixels;
  } catch {
    problem.value = "无法读取图片，请选择 5 MB 以内的 JPG、PNG 或 WebP 文件。";
  } finally {
    processing.value = false;
  }
}
async function save() {
  if (
    !draft.value ||
    !dirty.value ||
    saving.value ||
    processing.value ||
    conflict.value
  )
    return;
  saving.value = true;
  problem.value = "";
  try {
    const result = await send<AccountProfile>("me/profile", "PUT", draft.value);
    if (!alive) return;
    data.value = result;
    toast("个人资料已保存");
  } catch (e) {
    conflict.value = e instanceof ApiError && e.status === 409;
    problem.value = (e as Error).message;
  } finally {
    saving.value = false;
  }
}
</script>
<template>
  <h1>个人资料</h1>
  <p v-if="loading">正在加载资料…</p>
  <div v-if="error" class="alert" role="alert">
    {{ error }}<button @click="load">重试</button>
  </div>
  <form v-if="draft && user" @submit.prevent="save">
    <fieldset :disabled="saving || processing">
      <div class="row wrap">
        <Avatar
          :pixels="draft.avatar_rgba"
          :name="draft.display_name || user.email"
        />
        <div>
          <div class="row wrap">
            <input
              hidden
              ref="fileInput"
              type="file"
              accept="image/png,image/jpeg,image/webp"
              @change="preview"
            />
            <button type="button" class="outline" @click="fileInput?.click()">
              <Camera />更换头像
            </button>
            <button
              type="button"
              v-if="draft.avatar_rgba"
              @click="draft.avatar_rgba = ''"
            >
              移除头像
            </button>
          </div>
          <small>JPG、PNG 或 WebP，最多 5 MB。自动居中裁剪。</small>
        </div>
      </div>
      <label
        >昵称<input
          v-model="draft.display_name"
          maxlength="64"
          :placeholder="user.email.split('@')[0]"
      /></label>
      <label>登录邮箱<input type="email" readonly :value="user.email" /></label>
      <label
        >个人简介<textarea
          v-model="draft.bio"
          maxlength="280"
          rows="4"
          placeholder="记录你的兴趣和正在探索的主题"
        ></textarea>
      </label>
      <small>{{ draft.bio.length }} / 280</small>
      <div v-if="problem" class="alert" role="alert">
        {{ problem
        }}<button type="button" v-if="conflict" @click="load">重新加载</button>
      </div>
      <div class="row actions">
        <button class="primary" :disabled="!dirty || conflict">
          {{ saving ? "正在保存…" : "保存资料" }}
        </button>
        <button type="button" v-if="dirty && data" @click="draft = { ...data }">
          撤销更改
        </button>
      </div>
    </fieldset>
  </form>
</template>
<style scoped>
fieldset {
  border: 0;
  padding: 26px 0;
  margin: 0;
  min-width: 0;
  max-width: 580px;
  --size: 80px;
}
fieldset > .row {
  gap: 20px;
}
label {
  display: block;
  margin-top: 24px;
  font-weight: 600;
}
input:not([hidden]),
textarea {
  display: block;
  margin-top: 7px;
  width: 100%;
  font-weight: 400;
  border: 1px solid var(--line);
  border-radius: 7px;
  padding: 10px 12px;
  resize: vertical;
}
input[readonly] {
  background: #f4f4f7;
  color: #70707c;
}
small {
  display: block;
  margin-top: 8px;
}
.actions {
  margin-top: 26px;
}
</style>
