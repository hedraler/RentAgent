<script setup lang="ts">
import {computed} from 'vue'
import type {Unit} from './api'
const props=defineProps<{unit:Unit}>()
const room=computed(()=>props.unit.rentalMode==='ROOM')
const tint=computed(()=>({U101:'#e0ad69',U102:'#61978b',U103:'#90a8c5',U104:'#92a379',U105:'#c08e83',U106:'#739aaf',U108:'#b58e6a'}[props.unit.unitId] || '#7e9fac'))
const mirrored=computed(()=>['U101','U104','U106'].includes(props.unit.unitId))
</script>
<template>
<svg class="plan" viewBox="0 0 224 156" role="img" :aria-label="unit.name+' 模拟户型示意'" xmlns="http://www.w3.org/2000/svg">
 <g :transform="mirrored?'translate(224 0) scale(-1 1)':undefined" stroke="#6a786e" stroke-width=".8" stroke-linejoin="round">
   <path fill="#faf5e9" d="M29 22H195V133H29Z"/>
   <path fill="#eee1cf" d="M102 22H195V133H102Z"/>
   <path v-for="i in 10" :key="i" :d="'M103 '+(26+i*9)+'h91'" stroke="#dacdbb" stroke-width=".5"/>
   <path fill="#d8e3df" d="M30 22H66V68H30Z"/>
   <path v-for="i in 3" :key="'b'+i" :d="'M'+(30+9*i)+' 22 V68 M30 '+(22+11*i)+'h36'" stroke="#bbcfc8" stroke-width=".6"/>
   <rect x="35" y="26" width="25" height="13" rx="4" fill="#fff"/>
   <ellipse cx="42" cy="56" rx="5" ry="7" fill="#fff"/>
   <path d="M73 24H99V36H73Z" fill="#cdbda9"/>
   <path d="M79 24V36M91 24V36"/>
   <rect x="110" y="28" width="37" height="12" rx="1.5" fill="#faf7f1"/>
   <path d="M114 34H141M116 33L122 28M130 33L136 28"/>
   <rect x="116" y="55" width="62" height="62" rx="2" fill="#f7f2ea" stroke="#c4b5a4"/>
   <rect x="134" y="56" width="56" height="51" rx="3" fill="#fffdf9"/>
   <rect x="175" y="60" width="11" height="19" rx="2" fill="#fff"/>
   <rect x="175" y="84" width="11" height="19" rx="2" fill="#fff"/>
   <path :fill="tint" d="M134 56H166V107H134Z"/>
   <path fill="#fff" fill-opacity=".42" d="M162 56H171V107H162Z"/>
   <path stroke="#fff" stroke-opacity=".65" d="M138 57V106M142 57V106"/>
   <rect x="178" y="40" width="12" height="12" rx="1" fill="#caac8b"/>
   <rect x="178" y="111" width="12" height="12" rx="1" fill="#caac8b"/>
   <circle cx="184" cy="46" r="4" fill="#fff"/>
   <rect x="117" y="122" width="30" height="9" fill="#c7aa88"/>
   <g v-if="unit.unitId==='U101'">
    <rect x="35" y="81" width="49" height="33" rx="2" fill="#fff"/>
    <rect x="39" y="86" width="8" height="23" rx="2" fill="#fff"/>
    <rect x="50" y="81" width="32" height="33" fill="#adc6b4"/>
    <path d="M30 68H78" stroke-width="3" stroke="#394e4d"/>
   </g>
   <g v-else>
    <rect x="38" y="81" width="47" height="39" rx="2" fill="#e5dcca" stroke="#d7c9b1"/>
    <rect x="34" y="79" width="17" height="44" rx="3" :fill="tint"/>
    <rect x="38" y="84" width="14" height="32" rx="2" fill="#fff" fill-opacity=".35"/>
    <path d="M38 100H52"/>
    <circle cx="67" cy="99" r="10" fill="#bb9876"/>
    <circle cx="70" cy="98" r="3" fill="#f8eadf"/>
    <rect x="92" y="86" width="5" height="29" rx="1" fill="#697875"/>
   </g>
   <g fill="none" stroke="#394e4d" stroke-width="3.5" stroke-linecap="square">
    <path d="M29 49V22H195V133H29V70M66 22V67H54M38 67H29M102 22V50M102 74V133"/>
   </g>
   <path fill="none" stroke="#607a71" d="M30 70H50A20 20 0 0 0 30 50M103 74H126A23 23 0 0 0 103 51M54 67V52A15 15 0 0 0 39 67"/>
   <path stroke="#9fc3c5" stroke-width="4" d="M44 133H78M119 22H156M195 55V109"/>
   <g fill="#79a280" stroke="none">
    <circle cx="162" cy="38" r="6"/><circle cx="158" cy="32" r="4" fill="#9bb98c"/><circle cx="166" cy="33" r="5" fill="#669571"/>
    <circle cx="83" cy="122" r="5"/><circle cx="79" cy="119" r="4" fill="#99b68b"/>
   </g>
   <g v-if="room"><path fill="#f3f6f4" opacity=".72" d="M31 24H100V131H31Z" stroke="none"/><rect x="102" y="21" width="94" height="113" rx="2" fill="none" stroke="#148073" stroke-width="2.2" stroke-dasharray="4 2"/></g>
 </g>
</svg>
</template>
