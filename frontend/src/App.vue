<script setup lang="ts">
import { ref, onMounted, watch, nextTick } from "vue";
import {
  Layers,
  LayoutDashboard,
  Files,
  Network,
  FolderKanban,
  Settings2,
  Boxes,
  ChevronsUpDown,
  LogOut,
  Plus,
  Menu,
  Search,
  RefreshCw,
  ChevronRight,
  Check,
  ArrowRight,
  X,
} from "@lucide/vue";
import { api, send } from "./api/client";
import {
  page,
  user,
  current,
  projects,
  graph,
  summary,
  go,
  clear,
  refresh,
  choose,
  busy,
  notice,
  problem,
  dirty,
  canLeave,
} from "./state";
import Landscape from "./Landscape.vue";
import Overview from "./Overview.vue";
import Notes from "./Notes.vue";
import Projects from "./Projects.vue";
import Settings from "./Settings.vue";
import Versions from "./Versions.vue";
import Graph from "./Graph.vue";
import { installing, monitorInstallation } from "./installation";
monitorInstallation();
const nav = [
  { id: "overview", label: "项目概览", icon: LayoutDashboard },
  { id: "notes", label: "全部笔记", icon: Files },
  { id: "graph", label: "知识图谱", icon: Network },
  { id: "projects", label: "项目管理", icon: FolderKanban },
  { id: "settings", label: "工作区设置", icon: Settings2 },
  { id: "versions", label: "版本管理", icon: Boxes },
] as const;
const boot = ref(!!sessionStorage.getItem("token")),
  register = ref(false),
  email = ref(""),
  password = ref(""),
  repeat = ref(""),
  loading = ref(false),
  err = ref(""),
  mobile = ref(false),
  popup = ref(false),
  finder = ref<HTMLDialogElement>(),
  query = ref(""),
  searchBox = ref<HTMLInputElement>();
async function start() {
  user.value = await api("me");
  if (sessionStorage.getItem("versionsFor") === user.value?.id)
    page.value = "versions";
  void refresh();
}
async function login() {
  err.value = "";
  if (register.value && password.value !== repeat.value) {
    err.value = "两次输入的密码不一致";
    return;
  }
  loading.value = true;
  try {
    const result = await send<{ access_token: string }>(
      register.value ? "register" : "login",
      "POST",
      { email: email.value, password: password.value },
    );
    sessionStorage.setItem("token", result.access_token);
    password.value = repeat.value = "";
    await start();
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
function logout() {
  if (canLeave()) {
    clear();
    mobile.value = false;
    email.value = "";
    register.value = false;
  }
}
function find() {
  query.value = "";
  finder.value?.showModal();
  nextTick(() => searchBox.value?.focus());
}
watch(page, (next) => {
  mobile.value = false;
  if (next === "versions" && user.value)
    sessionStorage.setItem("versionsFor", user.value.id);
  else sessionStorage.removeItem("versionsFor");
});
onMounted(async () => {
  window.addEventListener("session-expired", () => {
    clear();
    err.value = "登录已过期，请重新登录";
  });
  window.addEventListener("beforeunload", (e) => {
    if (dirty.value) {
      e.preventDefault();
      e.returnValue = true;
    }
  });
  window.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "k" && user.value) {
      e.preventDefault();
      find();
    }
    if (e.key === "Escape") {
      popup.value = false;
      mobile.value = false;
    }
  });
  if (boot.value)
    try {
      await start();
    } catch (e) {
      err.value = (e as Error).message;
    } finally {
      boot.value = false;
    }
});
</script>
<template>
  <div v-if="boot" class="center">正在打开工作区…</div>
  <main v-else-if="!user" class="login">
    <section>
      <Landscape />
      <div class="brand"><Layers />Basic Memory</div>
      <div class="intro">
        <small>PERSONAL KNOWLEDGE BASE</small>
        <h1>让记忆生长。</h1>
        <p>用笔记记录思考，在图谱中发现关联。</p>
      </div>
    </section>
    <form @submit.prevent="login">
      <span class="logo"><Layers /></span>
      <h1>{{ register ? "创建账户" : "欢迎回来" }}</h1>
      <p>
        {{
          register
            ? "注册后将创建你的个人工作区。"
            : "登录你的 Basic Memory 工作区"
        }}
      </p>
      <label
        >邮箱地址<input
          v-model.trim="email"
          type="email"
          autocomplete="email"
          required
          placeholder="you@example.com"
      /></label>
      <label
        >密码<input
          v-model="password"
          type="password"
          :autocomplete="register ? 'new-password' : 'current-password'"
          :minlength="register ? 9 : 1"
          maxlength="256"
          :placeholder="register ? '至少 9 个字符' : '输入密码'"
          required
      /></label>
      <label v-if="register"
        >确认密码<input
          v-model="repeat"
          type="password"
          autocomplete="new-password"
          required
          placeholder="再次输入密码"
      /></label>
      <p class="error" role="alert" v-if="err">{{ err }}</p>
      <button class="primary" :disabled="loading">
        {{ loading ? "请稍候…" : register ? "创建账户" : "登录" }}<ArrowRight />
      </button>
      <button
        type="button"
        class="link"
        @click="
          register = !register;
          err = '';
        "
      >
        {{ register ? "已有账户？返回登录" : "还没有账户？创建账户" }}
      </button>
    </form>
  </main>
  <div v-else class="layout" @click="popup = false">
    <div v-if="mobile" class="scrim" @click="mobile = false"></div>
    <aside :class="{ show: mobile }">
      <div class="brand"><Layers />Basic Memory</div>
      <div class="picker" @click.stop>
        <button class="switch" @click="popup = !popup">
          <span class="avatar">{{ current?.name[0]?.toUpperCase() }}</span><span
            class="truncate"
            >{{ current?.name || "选择项目" }}</span
          ><ChevronsUpDown />
        </button>
        <div v-if="popup" class="popover">
          <button
            v-for="p in projects"
            :key="p.id"
            @click="
              popup = mobile = false;
              choose(p.id);
            "
          >
            <span class="truncate">{{ p.name }}</span><Check
              v-if="p.id === current?.id"
            /></button
          ><button
            @click="
              popup = false;
              go('projects');
            "
          >
            <FolderKanban />管理项目
          </button>
        </div>
      </div>
      <nav>
        <template v-for="item in nav" :key="item.id">
          <small v-if="item.id === 'overview' || item.id === 'projects'">{{
            item.id === "overview" ? "知识库" : "管理"
          }}</small>
          <button
            :class="{ active: item.id === page }"
            @click="
              go(item.id);
              mobile = false;
            "
          >
            <component :is="item.icon" />{{ item.label
            }}<span class="count" v-if="item.id === 'notes'">{{
              graph?.nodes.length
            }}</span>
          </button>
        </template>
      </nav>
      <button class="status" @click="go('versions')">
        <i :class="{ online: !installing && summary?.runtime.running }"></i
        >{{
          installing
            ? "引擎安装中"
            : summary?.runtime.running
              ? "引擎运行中"
              : "本地文件模式"
        }}<ChevronRight />
      </button>
      <footer>
        <span class="avatar">{{ user.email[0].toUpperCase() }}</span>
        <div class="truncate">
          {{ user.email
          }}<small>{{ user.is_admin ? "平台管理员" : "个人工作区" }}</small>
        </div>
        <button title="退出登录" @click="logout"><LogOut /></button>
      </footer>
    </aside>
    <main class="content">
      <header>
        <button class="hamburger" @click="mobile = true" aria-label="菜单">
          <Menu /></button
        ><span class="crumb">工作区 <ChevronRight /></span
        ><b>{{ nav.find((n) => n.id === page)?.label }}</b>
        <div class="spacer"></div>
        <button class="search" @click="find">
          <Search /><span>搜索笔记</span><kbd>Ctrl K</kbd>
        </button>
        <button
          class="icon"
          :disabled="busy"
          title="刷新项目"
          @click="refresh()"
        >
          <RefreshCw :class="{ spin: busy }" />
        </button>
        <button class="primary" :disabled="!current" @click="go('notes', '')">
          <Plus />新建笔记
        </button>
      </header>
      <div class="canvas">
        <div v-if="problem" role="alert" class="alert">
          {{ problem }} <button @click="refresh()">重试</button>
        </div>
        <template v-if="current">
          <Overview v-if="page === 'overview'" />
          <Notes v-if="page === 'notes'" :key="current.id" />
          <Graph v-if="page === 'graph'" full />
        </template>
        <Projects v-if="page === 'projects'" />
        <Settings v-if="page === 'settings'" />
        <Versions v-if="page === 'versions'" />
      </div>
    </main>
    <dialog ref="finder">
      <div class="row">
        <Search /><input
          ref="searchBox"
          v-model="query"
          placeholder="搜索当前项目的标题或路径"
        /><button @click="finder?.close()"><X /></button>
      </div>
      <div class="results">
        <button
          v-for="n in graph?.nodes.filter((n) =>
            n.path.toLowerCase().includes(query.toLowerCase()),
          )"
          :key="n.id"
          @click="
            finder?.close();
            go('notes', n.path);
          "
        >
          {{ n.path }}
        </button>
        <p
          v-if="
            !graph?.nodes.some((n) =>
              n.path.toLowerCase().includes(query.toLowerCase()),
            )
          "
        >
          没有匹配的笔记
        </p>
      </div>
    </dialog>
  </div>
  <div class="toast" role="status" v-if="notice">{{ notice }}</div>
</template>
