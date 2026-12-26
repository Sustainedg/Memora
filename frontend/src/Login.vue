<script setup lang="ts">
import { ref } from "vue";
import { ArrowRight } from "@lucide/vue";
import { send } from "./api/client";
import { router } from "./navigation";
import { sessionError as err, identify } from "./state";
import Landscape from "./Landscape.vue";
const register = ref(false),
  email = ref(""),
  password = ref(""),
  repeat = ref(""),
  loading = ref(false);
async function login() {
  if (loading.value) return;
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
    await identify();
    const area = router.currentRoute.value.query.area;
    await router.replace(
      area === "engine"
        ? "/admin/engine"
        : area === "platform"
          ? "/admin"
          : "/app",
    );
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
</script>
<template>
  <main class="login">
    <section>
      <Landscape />
      <div class="brand">
        <img class="brand-mark" src="/logo.svg" alt="" />Memora
      </div>
      <div class="intro">
        <small>PERSONAL KNOWLEDGE BASE</small>
        <h1>让记忆生长。</h1>
        <p>用笔记记录思考，在图谱中发现关联。</p>
      </div>
    </section>
    <form @submit.prevent="login">
      <img class="logo" src="/logo.svg" alt="Memora" />
      <h1>{{ register ? "创建账户" : "欢迎回来" }}</h1>
      <p>
        {{
          register ? "注册后将创建你的个人工作区。" : "登录你的 Memora 工作区"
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
</template>
