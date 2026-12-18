<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount } from "vue";
import * as d3 from "d3";
import { Network, Maximize2, ZoomIn, ZoomOut, Focus } from "@lucide/vue";
import { graph, go } from "./state";
import type { GraphNode } from "./api/contracts";
const props = defineProps<{ full?: boolean; focusPath?: string }>();
const view = computed(() => {
  const source = graph.value;
  const focus = props.focusPath;
  if (!source || !focus) return source;
  const edges = source.edges.filter(
    (e) => e.source === focus || e.target === focus,
  );
  const paths = new Set([focus, ...edges.flatMap((e) => [e.source, e.target])]);
  return { nodes: source.nodes.filter((n) => paths.has(n.id)), edges };
});
const el = ref<SVGSVGElement>();
let sim: d3.Simulation<GraphNode, undefined> | undefined,
  resize: ResizeObserver;
const zoom = d3.zoom<SVGSVGElement, unknown>().scaleExtent([0.15, 5]);
function scale(factor: number) {
  if (el.value) {
    const svg = d3.select(el.value);
    if (factor) svg.call(zoom.scaleBy, factor);
    else svg.call(zoom.transform, d3.zoomIdentity);
  }
}
function draw() {
  sim?.stop();
  if (!el.value) return;
  const svg = d3.select(el.value);
  svg.selectAll("*").remove();
  const nodes: GraphNode[] = view.value?.nodes.map((n) => ({ ...n })) || [];
  if (!nodes.length) return;
  const edges = view.value!.edges.map((e) => ({ ...e }));
  const { width, height } = el.value.getBoundingClientRect();
  if (props.focusPath) {
    const focus = nodes.find((n) => n.id === props.focusPath);
    if (focus) {
      focus.fx = width / 2;
      focus.fy = height / 2;
      const neighbors = nodes.filter((n) => n !== focus);
      if (neighbors.length <= 8) {
        neighbors.forEach((node, index) => {
          const angle = (2 * Math.PI * index) / neighbors.length - Math.PI / 2;
          node.fx = width / 2 + Math.cos(angle) * width * 0.32;
          node.fy = height / 2 + Math.sin(angle) * height * 0.36;
        });
      }
    }
  }
  const layer = svg.append("g");
  svg
    .call(zoom.on("zoom", (e) => layer.attr("transform", e.transform)))
    .call(zoom.transform, d3.zoomIdentity);
  const lines = layer
    .selectAll("line")
    .data(edges as d3.SimulationLinkDatum<GraphNode>[])
    .join("line")
    .attr("stroke", "#c4bfd6");
  const dots = layer
    .selectAll("g")
    .data(nodes)
    .join("g")
    .style("cursor", "pointer")
    .on("click", (_, n) => go("notes", n.path));
  dots.append("title").text((n) => n.path);
  dots
    .append("circle")
    .attr("r", (n) =>
      props.focusPath
        ? n.id === props.focusPath
          ? 8
          : 5
        : 6 + Math.min(n.links, 9),
    )
    .attr("fill", (n) =>
      n.id === props.focusPath
        ? "#7145da"
        : props.focusPath
          ? "#9790b0"
          : n.links
            ? "#8261ca"
            : "#aba8b8",
    )
    .attr("stroke", "white")
    .attr("stroke-width", 2);
  dots
    .append("text")
    .attr("text-anchor", "middle")
    .attr("y", (n) =>
      !props.focusPath ? 26 : n.id === props.focusPath ? -15 : 18,
    )
    .attr("paint-order", "stroke")
    .attr("stroke", props.focusPath ? "#fafafd" : "#fff")
    .attr("stroke-width", 3)
    .text((n) => {
      const limit = props.focusPath && n.id !== props.focusPath ? 6 : 14;
      return n.title.length > limit ? n.title.slice(0, limit) + "…" : n.title;
    });
  sim = d3
    .forceSimulation(nodes)
    .force(
      "link",
      d3
        .forceLink<GraphNode, d3.SimulationLinkDatum<GraphNode>>(edges)
        .id((d) => d.id)
        .distance(props.focusPath ? 64 : 89),
    )
    .force("charge", d3.forceManyBody().strength(props.focusPath ? -78 : -190))
    .force("center", d3.forceCenter(width / 2, height / 2))
    .force("x", d3.forceX(width / 2))
    .force("y", d3.forceY(height / 2))
    .force("collision", d3.forceCollide(32))
    .on("tick", () => {
      dots.attr("transform", (n) => "translate(" + n.x + "," + n.y + ")");
      lines
        .attr("x1", (e) => (e.source as GraphNode).x!)
        .attr("y1", (e) => (e.source as GraphNode).y!)
        .attr("x2", (e) => (e.target as GraphNode).x!)
        .attr("y2", (e) => (e.target as GraphNode).y!);
    });
}
onMounted(() => {
  resize = new ResizeObserver(draw);
  resize.observe(el.value!);
});
watch(view, draw);
onBeforeUnmount(() => {
  resize?.disconnect();
  sim?.stop();
});
</script>
<template>
  <section class="panel map" :class="{ full }">
    <div class="head">
      <h2><Network />{{ focusPath ? "局部图谱" : "知识图谱" }}</h2>
      <button v-if="!full" @click="go('graph')" title="展开图谱">
        <Maximize2 /></button
      ><small v-else
        >{{ view?.nodes.length }} 个节点 ·
        {{ view?.edges.length }} 条关联</small
      >
    </div>
    <div class="plot">
      <svg ref="el"></svg>
      <div v-if="!view?.nodes.length" class="empty">
        <Network />
        <h3>暂无知识节点</h3>
        <p>保存笔记后，关联将在这里呈现</p>
      </div>
      <div v-else-if="full" class="tools">
        <button @click="scale(1.25)" title="放大"><ZoomIn /></button
        ><button @click="scale(0.8)" title="缩小"><ZoomOut /></button
        ><button @click="scale(0)" title="居中"><Focus /></button>
      </div>
    </div>
  </section>
</template>
