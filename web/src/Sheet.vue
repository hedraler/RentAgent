<script setup lang="ts">
import {ref,onMounted,onBeforeUnmount} from 'vue'
import {X} from 'lucide-vue-next'
defineProps<{title:string;locked?:boolean}>()
const emit=defineEmits<{close:[]}>()
const el=ref<HTMLDialogElement>()
onMounted(()=>el.value?.showModal())
onBeforeUnmount(()=>el.value?.close())
</script>
<template>
  <dialog ref="el" :aria-label="title" @cancel.prevent="!locked&&emit('close')">
    <div class="dialog-head">
      <span class="inline"><slot name="icon"/>{{title}}</span>
      <button class="icon" aria-label="关闭" :disabled="locked" @click="emit('close')"><X :size="20"/></button>
    </div>
    <slot/>
  </dialog>
</template>
