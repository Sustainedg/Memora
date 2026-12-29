<script setup lang="ts">
import { ref, reactive, computed } from "vue";
import { ArrowRight, Check, LoaderCircle } from "@lucide/vue";
import Landscape from "./Landscape.vue";
import { useInitialization, type WizardData } from "./initialization";

const steps = ["管理员", "数据存储", "检索模型"];
const step = ref(0);
const email = ref(""),
  password = ref(""),
  repeat = ref(""),
  code = ref("");
const database = ref("sqlite");
const postgres = reactive({
  host: "",
  port: 5432,
  database: "platform",
  username: "",
  password: "",
});
const model = ref<WizardData["model"]>("zh");
const key = ref("");
const base = ref("");
const embeddingModel = ref("");
const dimensions = ref<number | undefined>(undefined);
const rerank = ref(false);
const warning = ref("");
const { state, busy, error, submit } = useInitialization(() =>
  location.replace("/admin"),
);
const heading = computed(
  () => ["创建管理员账号", "选择数据存储方式", "设置知识检索"][step.value],
);
function next() {
  if (busy.value) return;
  warning.value = "";
  if (step.value === 0 && password.value !== repeat.value) {
    warning.value = "两次输入的密码不一致。";
    return;
  }
  if (step.value < 2) {
    step.value++;
    return;
  }
  void submit(
    {
      email: email.value,
      password: password.value,
      postgres: database.value === "postgres" ? { ...postgres } : null,
      model: model.value,
      api_key:
        model.value === "openai" || model.value === "custom"
          ? key.value
          : undefined,
      api_base:
        model.value === "openai" || model.value === "custom"
          ? base.value || undefined
          : undefined,
      embedding_model:
        model.value === "custom" ? embeddingModel.value : undefined,
      dimensions: model.value === "custom" ? dimensions.value : undefined,
      rerank: rerank.value,
    },
    code.value,
  );
}
</script>
<template>
  <main class="wizard">
    <div class="shell">
      <div class="cover">
        <Landscape />
        <div class="brand">
          <img class="brand-mark" src="/logo.svg" alt="" />Memora
        </div>
        <strong>初始化知识平台</strong>
      </div>
      <div class="inner">
        <div v-if="busy" class="waiting" role="status">
          <LoaderCircle class="spin" />
          <h1>
            {{
              !state
                ? "正在读取初始化状态"
                : state.status === "starting"
                  ? "正在启动知识平台"
                  : "正在初始化平台"
            }}
          </h1>
          <p>启动后将自动进入管理后台登录页。</p>
        </div>
        <form v-else @submit.prevent="next">
          <ol>
            <li
              v-for="(label, i) in steps"
              :key="label"
              :class="{ active: step >= i }"
              :aria-current="step === i ? 'step' : undefined"
            >
              <span
                ><Check v-if="step > i" /><template v-else>{{
                  i + 1
                }}</template></span
              >{{ label }}
            </li>
          </ol>
          <h1>{{ heading }}</h1>
          <div :key="step" class="fields">
            <template v-if="step === 0">
              <p>此账号负责管理共享引擎。平台会自动生成并保存签名密钥。</p>
              <label v-if="state?.requires_code"
                >一次性安装码<input
                  v-model.trim="code"
                  type="password"
                  autocomplete="off"
                  required
                  maxlength="128"
                />
                <small
                  >在服务器数据目录查看 setup.code。使用 Docker 时运行</small
                ><code
                  >docker compose exec platform cat
                  /var/lib/memora/setup.code</code
                >
              </label>
              <label
                >管理员邮箱<input
                  v-model.trim="email"
                  type="email"
                  required
                  maxlength="320"
                  placeholder="admin@example.com"
                  autocomplete="username"
              /></label>
              <div class="pair">
                <label
                  >设置密码<input
                    v-model="password"
                    type="password"
                    minlength="9"
                    maxlength="256"
                    autocomplete="new-password"
                    placeholder="至少 9 个字符"
                    required
                /></label>
                <label
                  >确认密码<input
                    v-model="repeat"
                    type="password"
                    minlength="9"
                    maxlength="256"
                    autocomplete="new-password"
                    placeholder="再次输入密码"
                    required
                /></label>
              </div>
            </template>
            <template v-else-if="step === 1">
              <p>
                笔记以 Markdown
                文件保存在数据目录中，数据库保存账号、项目和索引。
              </p>
              <label class="choice"
                ><input v-model="database" type="radio" value="sqlite" /><span
                  ><b>SQLite · 推荐起步</b
                  ><small>使用本机文件，无需额外安装数据库。</small></span
                ></label
              >
              <label class="choice"
                ><input v-model="database" type="radio" value="postgres" /><span
                  ><b>PostgreSQL</b
                  ><small
                    >适合已有数据库服务、需要多人并发使用的团队。</small
                  ></span
                ></label
              >
              <template v-if="database === 'postgres'">
                <div class="pair">
                  <label
                    >服务器地址<input
                      v-model.trim="postgres.host"
                      placeholder="db.example.com"
                      maxlength="253"
                      required
                  /></label>
                  <label
                    >端口<input
                      type="number"
                      min="1"
                      max="65535"
                      v-model.number="postgres.port"
                      required
                  /></label>
                </div>
                <label
                  >已创建的空平台库<input
                    v-model.trim="postgres.database"
                    maxlength="63"
                    required
                /></label>
                <div class="pair">
                  <label
                    >数据库用户<input
                      v-model.trim="postgres.username"
                      maxlength="63"
                      required
                  /></label>
                  <label
                    >数据库密码<input
                      v-model="postgres.password"
                      type="password"
                      maxlength="1024"
                      autocomplete="off"
                      required
                  /></label>
                </div>
                <p>
                  账号需要建库权限。平台将创建 basic_memory_shared
                  引擎库，请确保服务器支持 pgvector 和 pg_trgm。
                </p>
              </template>
              <p>初始化完成后，切换数据库需要迁移数据。</p>
            </template>
            <template v-else>
              <p>
                所有工作区共用以下设置。以后可在管理后台更换模型并重建索引。
              </p>
              <label
                >向量模型<select v-model="model">
                  <option value="zh">本地中文 · BGE Small ZH</option>
                  <option value="en">本地英文 · BGE Small EN</option>
                  <option value="openai">
                    OpenAI · text-embedding-3-small
                  </option>
                  <option value="custom">自定义 API 地址 · OpenAI 兼容</option>
                </select></label
              >
              <template v-if="model === 'openai' || model === 'custom'">
                <label
                  >API 地址<input
                    v-model.trim="base"
                    type="url"
                    :required="model === 'custom'"
                    maxlength="1000"
                    placeholder="https://api.openai.com/v1"
                /></label>
                <template v-if="model === 'custom'">
                  <label
                    >模型名称<input
                      v-model.trim="embeddingModel"
                      maxlength="200"
                      placeholder="BAAI/bge-m3"
                      required
                  /></label>
                  <label
                    >向量维度<input
                      v-model.number="dimensions"
                      type="number"
                      min="1"
                      max="65536"
                      placeholder="1024"
                      required
                  /></label>
                </template>
                <label
                  >API 密钥<input
                    v-model.trim="key"
                    type="password"
                    autocomplete="off"
                    maxlength="2000"
                    required
                /></label>
                <p>
                  生成向量时，所有工作区的笔记内容和检索词会发送给该服务，可能产生费用。
                </p>
              </template>
              <p v-else>首次使用会下载本地模型。笔记和检索词在服务器内处理。</p>
              <label class="choice"
                ><span
                  ><b>启用本地重排序</b
                  ><small
                    >使用 Jina Reranker Tiny EN
                    对候选结果再排序，适合英文内容，会增加内存占用和搜索耗时。</small
                  ></span
                ><input type="checkbox" v-model="rerank"
              /></label>
              <p>
                确认后将在
                {{ database === "sqlite" ? "SQLite" : "PostgreSQL" }}
                创建平台并设置管理员 {{ email }}。登录后系统会自动准备 Basic
                Memory 引擎，可在「平台概览」查看进度。
              </p>
            </template>
          </div>
          <p role="alert" v-if="warning" class="error">{{ warning }}</p>
          <div class="actions">
            <button
              v-if="step"
              type="button"
              @click="
                step--;
                warning = '';
                error = '';
              "
            >
              上一步
            </button>
            <button class="primary" type="submit">
              {{ step === 2 ? "完成初始化" : "下一步" }}<ArrowRight />
            </button>
          </div>
        </form>
        <p role="alert" class="error" v-if="error">{{ error }}</p>
      </div>
    </div>
  </main>
</template>
<style scoped>
.wizard {
  min-height: 100dvh;
  padding: clamp(14px, 5vh, 64px) 14px;
  display: grid;
  place-items: center;
  background: #edf3ee;
}
.shell {
  background: white;
  width: min(620px, 100%);
  min-width: 0;
  border: 1px solid #dce6df;
  border-radius: 22px;
  overflow: hidden;
  box-shadow: 0 14px 54px #173b3010;
}
.cover {
  position: relative;
  isolation: isolate;
  padding: 28px clamp(22px, 6vw, 44px);
  height: 146px;
  background: #e6f0e9;
}
.cover .brand {
  height: auto;
  padding: 0;
}
.cover .landscape {
  z-index: -2;
}
.cover:before {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(
    90deg,
    #f1f6ed 2%,
    #f1f6ede6 25%,
    transparent 84%
  );
  z-index: -1;
}
.cover strong {
  display: block;
  margin-top: 17px;
  font-size: 24px;
}
.inner {
  padding: 28px clamp(22px, 6vw, 44px) 36px;
}
ol,
li,
.actions,
.choice {
  display: flex;
  align-items: center;
}
ol {
  justify-content: space-between;
  margin: 0 0 28px;
  padding: 0;
  gap: 10px;
}
li {
  gap: 7px;
  color: #73827d;
  font-size: 13px;
}
li span {
  border-radius: 50%;
  background: #eef2ef;
  display: grid;
  place-items: center;
  width: 25px;
  height: 25px;
}
.active {
  background: transparent;
  color: var(--green);
  font-weight: 600;
}
.active span {
  color: white;
  background: var(--green);
}
h1 {
  font-size: 21px;
}
.fields,
label {
  display: grid;
  gap: 14px;
  min-width: 0;
}
label {
  gap: 6px;
}
.pair {
  margin-top: 0;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
}
.choice {
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 14px;
  gap: 12px;
  cursor: pointer;
}
.choice:has(:checked) {
  background: #f1f9f4;
  border-color: #478f78;
}
.choice span {
  flex: 1;
}
.choice small {
  display: block;
  margin-top: 3px;
  color: #526c62;
}
input[type="radio"] {
  accent-color: var(--green);
  flex: none;
  width: 16px;
  height: 16px;
}
input[type="checkbox"] {
  flex: none;
}
.actions {
  margin-top: 26px;
  justify-content: space-between;
}
.primary {
  margin-left: auto;
}
p,
code {
  overflow-wrap: anywhere;
  color: #556b62;
}
code {
  font-size: 12px;
}
.error {
  margin-top: 12px;
  color: #a02a20;
}
.waiting {
  text-align: center;
  padding: 30px 0;
}
@media (max-width: 480px) {
  .pair {
    grid-template-columns: 1fr;
  }
  li {
    font-size: 12px;
    gap: 4px;
  }
  ol {
    gap: 4px;
  }
  .cover {
    height: 128px;
  }
}
</style>
