<script setup lang="ts">
import Conversation from './Conversation.vue'
import type { Host } from './api'
const host: Host =
  import.meta.env.MODE === 'transit-lab'
    ? { account: 'isolated', laboratory: true, transport: (path, options) => fetch(path, options) }
    : { account: 'demo' }
</script>
<template>
  <Conversation :host="host" />
</template>
