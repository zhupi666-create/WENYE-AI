<script setup>
import logoUrl from '../../public/brand/wenye-logo.png?url'
import iconUrl from '../../public/brand/wenye-icon.png?url'

defineProps({
  icon: Boolean,
  responsive: Boolean
})
</script>

<template>
  <picture class="brand-logo">
    <source v-if="responsive" media="(max-width: 1120px)" :srcset="iconUrl" />
    <img :src="icon ? iconUrl : logoUrl" alt="问野 AI" />
  </picture>
</template>

<style scoped>
.brand-logo {
  display: block;
  min-width: 0;
  max-width: 100%;
}
.brand-logo img {
  display: block;
  width: 100%;
  height: auto;
  max-height: 100%;
  object-fit: contain;
}
</style>
