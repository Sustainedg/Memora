<script setup lang="ts">
import { ref, watch, onMounted, onBeforeUnmount } from "vue";
import * as d3 from "d3";
import { Network, Maximize2, ZoomIn, ZoomOut, Focus } from "@lucide/vue";
import { graph, go } from "./state";
import type { GraphNode } from "./api/contracts";
defineProps<{ full?: boolean }>();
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
  const nodes: GraphNode[] = graph.value?.nodes.map((n) => ({ ...n })) || [];
  if (!nodes.length) return;
  const edges = graph.value!.edges.map((e) => ({ ...e }));
  const { width, height } = el.value.getBoundingClientRect();
  const layer = svg.append("g");
  svg
    .call(zoom.on("zoom", (e) => layer.attr("transform", e.transform)))
    .call(zoom.transform, d3.zoomIdentity);
  const lines = layer
    .selectAll("line")
    .data(edges as d3.SimulationLinkDatum<GraphNode>[])
    .join("line")
    .attr("stroke", "#adc5bd");
  const dots = layer
    .selectAll("g")
    .data(nodes)
    .join("g")
    .style("cursor", "pointer")
    .on("click", (_, n) => go("notes", n.path));
  dots
    .append("circle")
    .attr("r", (n) => 6 + Math.min(n.links, 9))
    .attr("fill", (_, i) => ["#227761", "#d29447", "#5591aa", "#749471"][i % 4])
    .attr("stroke", "white")
    .attr("stroke-width", 2);
  dots
    .append("text")
    .attr("text-anchor", "middle")
    .attr("y", 26)
    .text((n) => n.title.slice(0, 14));
  sim = d3
    .forceSimulation(nodes)
    .force(
      "link",
      d3
        .forceLink<GraphNode, d3.SimulationLinkDatum<GraphNode>>(edges)
        .id((d) => d.id)
        .distance(89),
    )
    .force("charge", d3.forceManyBody().strength(-190))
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
watch(graph, draw);
onBeforeUnmount(() => {
  resize?.disconnect();
  sim?.stop();
});
</script>
<template>
  <section class="panel map" :class="{ full }">
    <div class="head">
      <h2><Network />知识图谱</h2>
      <button v-if="!full" @click="go('graph')" title="展开图谱">
        <Maximize2 /></button
      ><small v-else
        >{{ graph?.nodes.length }} 个节点 ·
        {{ graph?.edges.length }} 条关联</small
      >
    </div>
    <div class="plot">
      <svg ref="el"></svg>
      <div v-if="!graph?.nodes.length" class="empty">
        <Network />
        <h3>暂无知识节点</h3>
        <p>保存笔记后，关联将在这里呈现</p>
      </div>
      <div v-else class="tools">
        <button @click="scale(1.25)" title="放大"><ZoomIn /></button
        ><button @click="scale(0.8)" title="缩小"><ZoomOut /></button
        ><button @click="scale(0)" title="居中"><Focus /></button>
      </div>
    </div>
  </section>
</template>
