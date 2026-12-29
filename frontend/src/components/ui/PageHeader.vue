<script setup>
defineProps({ title: { type: String, required: true } })
</script>

<template>
  <header class="workspace-header">
    <h1>{{ title }}</h1>
    <div class="header-actions"><slot /></div>
  </header>
</template>

<style scoped>
.workspace-header {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px var(--page-gutter);
  background: var(--workspace);
}
h1 {
  flex: none;
  max-width: 50%;
  margin: 0;
  color: var(--brand-deep);
  font-size: 26px;
  font-weight: 600;
  line-height: 1.3;
  overflow-wrap: anywhere;
  text-wrap: balance;
}
.header-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-left: auto;
  min-width: 0;
}
.header-actions :slotted(button) {
  min-height: 31px;
  white-space: nowrap;
}
@media (max-width: 640px) {
  .workspace-header { gap: 8px; }
  h1 { max-width: calc(100% - 132px); }
  .header-actions { gap: 5px; }
}
</style>
