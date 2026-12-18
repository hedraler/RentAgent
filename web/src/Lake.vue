<template>
<svg viewBox="0 0 460 151" fill="none" aria-hidden="true" class="lake" preserveAspectRatio="xMidYMax slice">
  <defs>
    <linearGradient id="haze" x2="0" y2="1">
      <stop stop-color="#c8e1d9"/><stop offset="1" stop-color="#e1efe7"/>
    </linearGradient>
    <linearGradient id="water" x2="0" y2="1">
      <stop stop-color="#a4cdc1" stop-opacity=".48"/><stop offset="1" stop-color="#e6f1eb" stop-opacity="0"/>
    </linearGradient>
  </defs>
  <circle cx="320" cy="59" r="24" fill="#f5d49c"/>
  <path fill="url(#haze)" d="M0 69q30-24 64-13t52 7q45-21 76 0t66-4Q287 34 329 67t64-12q31-34 67-16v66H0"/>
  <path d="M0 80Q51 52 107 82T206 75Q225 69 251 80T329 79Q365 57 425 83L460 70V105H0" fill="#bddacf" opacity=".7"/>
  <path d="M0 91Q32 88 67 97T155 90Q212 86 234 99L0 105M233 101L277 96 Q336 93 390 84L460 73V104" fill="#a3c6b9" opacity=".73"/>
  <g fill="#639a8a">
    <path d="M375 92V55H397V92ZM385 19H387V35H385Z"/>
    <path v-for="n in 5" :key="n" :transform="'translate(386 '+(27+n*11)+') scale('+(0.65+n*0.1)+')'" d="M0-9Q7-1 18-1Q14 2 8 2V7H-8V2Q-14 2-18-1Q-7-1 0-9"/>
    <path d="M341 99Q357 87 366 91Q369 86 379 89Q388 81 404 89Q412 84 420 90L428 99Z"/>
  </g>
  <path d="M379 49h14m-16 11h18m-18 11h18m-19 11h20" stroke="#c8ded4" stroke-width="3" stroke-dasharray="2 3"/>
  <path fill="url(#water)" d="M0 104H460V151H0Z"/>
  <g stroke="#609b8c" stroke-linecap="round" stroke-width="1.25">
    <path fill="#7eb09e" d="M35 105C94 105 109 66 162 66S231 105 289 105H214Q162 43 110 105Z"/>
    <path d="M50 99C91 95 111 60 162 60S234 97 270 99"/>
    <path d="M65 97v5m12-11v8m13-15v9m12-16v10m12-16v10m12-14v9m12-13v8m12-11v7m12-8v7m12-7v7m12-5v8m12-4v9m12-5v10m12-4v10m12-3v9m13-2v8m12-2v6"/>
    <path d="M0 105H460M111 105Q162 42 213 105" stroke-width="2"/>
    <path d="M212 28q7-1 10 4q1-6 8-8M244 37q4 0 7 4q1-5 6-6M190 46q4-1 7 2q2-4 6-4"/>
    <path opacity=".52" d="M43 113H105m7 0h12m53 5h94m12 0h12M358 111h50M79 124h78m10 0h8M27 119h4M273 126h29m28 9h27m25-9h48M120 108q42 11 81 0"/>
    <path d="M304 109h34m-41 5h21m14 0h10" stroke="#eabe83" opacity=".8"/>
  </g>
  <g transform="translate(292 120)" fill="#427f71">
    <path d="M0 0Q24 4 52 0L46 6H6Z"/>
    <path d="M12 1L16-7H36L40 1Z" fill="#bc935e"/>
    <path d="M10-5L16-9H36L41-5Z"/>
    <path d="M18-4V2M25-4V2M34-4V2" stroke="#f4e7c8" stroke-width="3"/>
    <path d="M5-2L-4 8M2 9H48" stroke="#629d8d" stroke-linecap="round"/>
  </g>
</svg>
</template>
