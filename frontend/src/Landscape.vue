<template>
  <svg
    viewBox="0 0 1000 230"
    preserveAspectRatio="xMaxYMid slice"
    class="landscape"
    aria-hidden="true"
  >
    <defs>
      <linearGradient id="sky" x2="0" y2="1">
        <stop stop-color="#c6dfda" />
        <stop offset=".67" stop-color="#f9eace" />
        <stop offset="1" stop-color="#e9dbc0" />
      </linearGradient>
      <linearGradient id="haze">
        <stop stop-color="#edf2e9" />
        <stop offset=".28" stop-color="#edf2e9" stop-opacity=".96" />
        <stop offset=".71" stop-color="#edf2e9" stop-opacity="0" />
      </linearGradient>
      <filter id="grain">
        <feTurbulence
          type="fractalNoise"
          baseFrequency=".52"
          numOctaves="3"
          stitchTiles="stitch"
        />
      </filter>
      <path
        id="pine"
        d="M0 0 -2 8 -1 7 -4 13 -2 12 -6 20 -3 18 -8 27 -4 25 -9 32 -1 30 -1 36 1 36 1 30 9 32 4 25 8 27 3 18 6 20 2 12 4 13 1 7 2 8Z"
      />
    </defs>
    <path fill="url(#sky)" d="M0 0h1000v230H0z" />
    <circle cx="766" cy="79" r="40" fill="#fff5d9" />
    <path
      fill="#faf4de"
      opacity=".65"
      d="M520 67q19-5 42-4t40-3q22-3 98 7zM791 42q21-6 48-4t102 4z"
    />
    <path
      v-for="(ridge, i) in ridges"
      :key="i"
      :fill="ridge.color"
      :d="ridge.path"
    />
    <path d="M520 163H1000V230H520z" fill="#abcac0" />
    <path
      fill="#ffeec8"
      opacity=".8"
      d="M640 164h193l-104 3 83 2-118 1 104 3-170 1 127-3-68-3zM737 177h75l-50 2 40 2-112 1zM605 186h165l-51 2z"
    />
    <g v-for="(layer, i) in forests" :key="i" :fill="layer.color">
      <path :d="layer.path" />
      <use
        v-for="tree in layer.trees"
        :key="tree"
        href="#pine"
        :transform="tree"
      />
    </g>
    <g stroke="#375e57" fill="none" stroke-width="1.7" stroke-linecap="round">
      <path
        d="M645 55q6 0 10 5 3-6 10-8M683 39q4 0 7 4 2-4 6-5M677 70q4 0 6 3 2-3 6-4"
      />
    </g>
    <path fill="url(#haze)" d="M0 0h1000v230H0z" />
    <path filter="url(#grain)" opacity=".14" d="M0 0h1000v230H0z" />
  </svg>
</template>
<script setup lang="ts">
const noise = (x: number) =>
  Math.sin(x * 0.11) * 2 + Math.sin(x * 0.34) + Math.sin(x * 1.27) * 0.7;
function line(
  start: number,
  end: number,
  height: (x: number) => number,
  color: string,
) {
  let path = "M" + start + " 240";
  for (let x = start; x <= end; x++)
    path += "L" + x + " " + height(x).toFixed(1);
  return { color, path: path + "L" + end + " 240Z" };
}
const ridges = ["#b3cbc1", "#90b4ab", "#66968e", "#427b72"].map((c, i) =>
  line(
    100,
    1000,
    (x) =>
      111 +
      i * 17 +
      Math.sin(x / 52 + i * 2) * 16 +
      Math.cos(x / 27 + i) * 6 +
      Math.sin(x / 9) * 1.7 -
      Math.max(0, x - 814) * 0.31 +
      noise(x),
    c,
  ),
);
function forest(
  a: number,
  b: number,
  color: string,
  base: (x: number) => number,
  h: number,
) {
  const trees = [];
  for (let x = a; x < b; x += 2) {
    const s =
      (0.12 + Math.sin(x * 362.2) ** 4) * h * (0.15 + Math.abs(x - 730) / 290);
    trees.push(
      "translate(" + x + "," + (base(x) - 30 * s + 2) + ") scale(" + s + ")",
    );
  }
  return { ...line(a, b, base, color), trees };
}
const forests = [
  forest(
    770,
    1000,
    "#336c62",
    (x) =>
      184 +
      Math.max(0, 835 - x) ** 2 * 0.015 -
      (x - 770) * 0.28 +
      Math.sin(x / 29) * 4,
    0.63,
  ),
  forest(
    320,
    700,
    "#427769",
    (x) =>
      196 +
      Math.max(0, x - 625) ** 2 * 0.012 +
      (x - 700) * 0.23 +
      Math.sin(x / 30) * 6,
    0.9,
  ),
  forest(
    810,
    1000,
    "#164e47",
    (x) => 235 - (x - 810) * 0.35 + Math.cos(x / 26) * 6,
    2.2,
  ),
  forest(
    280,
    650,
    "#22594f",
    (x) => 229 + (x - 650) * 0.25 + Math.sin(x / 20) * 4,
    1.6,
  ),
];
</script>
