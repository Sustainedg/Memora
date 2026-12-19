import { createApp } from "vue";
import App from "./App.vue";
import "./style.css";
import { router } from "./router";
if (location.pathname === "/initialize") {
  void import("./Initialize.vue").then(({ default: Initialize }) =>
    createApp(Initialize).mount("#app"),
  );
} else {
  createApp(App).use(router).mount("#app");
}
