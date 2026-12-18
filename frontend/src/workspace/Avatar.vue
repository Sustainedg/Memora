<script setup lang="ts">
import { ref, watchEffect } from "vue";
import { avatarSize } from "./profile";
const props = defineProps<{ pixels?: string; name: string }>();
const canvas = ref<HTMLCanvasElement>();
watchEffect(
  () => {
    if (!props.pixels || !canvas.value) return;
    const bytes = Uint8ClampedArray.from(atob(props.pixels), (c) =>
      c.charCodeAt(0),
    );
    canvas.value
      .getContext("2d")
      ?.putImageData(new ImageData(bytes, avatarSize, avatarSize), 0, 0);
  },
  { flush: "post" },
);
</script>
<template>
  <canvas
    v-if="pixels"
    ref="canvas"
    class="portrait"
    :width="avatarSize"
    :height="avatarSize"
    aria-label="个人头像"
  ></canvas
  ><span v-else class="portrait">{{ Array.from(name)[0]?.toUpperCase() }}</span>
</template>
<style scoped>
.portrait {
  display: grid;
  place-items: center;
  width: var(--size, 30px);
  height: var(--size, 30px);
  border-radius: 50%;
  background: #e5defb;
  color: #603eaa;
  font-weight: 600;
  font-size: calc(var(--size, 30px) * 0.43);
  flex: none;
}
</style>
