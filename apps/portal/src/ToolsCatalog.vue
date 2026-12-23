<script setup>
import { computed, ref } from 'vue'
import HolidayDecor from './HolidayDecor.vue'
const props=defineProps({tools:{type:Array,required:true}})
const search=ref(''), category=ref('all')
const meta={
 bookmarks:{icon:'i-lucide-bookmark',description:'Создайте удобную навигацию по листам чертежей.',category:'documents'},
 signatures:{icon:'i-lucide-file-signature',description:'Найдите подписи и проверьте список подписантов.',category:'documents'},
 kac:{icon:'i-lucide-folder-cog',description:'Соберите основной документ и коммерческие предложения.',category:'documents'},
 pd:{icon:'i-lucide-file-text',description:'Проверьте и исправьте оформление DOCX по шаблону КДФП.',category:'documents'},
 kp:{icon:'i-lucide-file-spreadsheet',description:'Извлеките материалы из КП и подготовьте таблицу для КАЦ.',category:'documents'},
 'supplier-approval':{icon:'i-lucide-file-check',description:'Подготовьте таблицу для заказчика и КП на согласование.',category:'documents'},
 transport:{icon:'i-lucide-route',description:'Постройте маршрут поставки и сравните авто и ЖД.',category:'calculations'},
 trench:{icon:'i-lucide-ruler',description:'Трассы, колодцы и объёмы земляных работ.',category:'calculations'}
}
const filters=[{label:'Все инструменты',value:'all'},{label:'Документы',value:'documents'},{label:'Расчёты',value:'calculations'}]
const cards=computed(()=>props.tools.map(tool=>({...tool,...(meta[tool.id]??{icon:'i-lucide-files',description:'Откройте инструмент для работы с проектом.',category:'documents'})})).filter(tool=>(category.value==='all'||tool.category===category.value)&&[tool.title,tool.description].join(' ').toLocaleLowerCase('ru').includes(search.value.trim().toLocaleLowerCase('ru'))))
</script>
<template>
<section class="mx-auto w-full max-w-[1520px] px-5 py-9 sm:px-10 sm:py-12 relative">
<HolidayDecor placement="sides"/>
<h1 class="text-4xl font-bold tracking-tight text-highlighted">Инструменты</h1>
<p class="mt-3 text-lg text-muted">Выберите инструмент для работы с проектными документами.</p>
<UInput v-model="search" aria-label="Найти инструмент" placeholder="Найти инструмент" size="xl" class="mt-8 w-full max-w-4xl" />
<div class="mt-5 flex flex-wrap gap-3" role="group" aria-label="Категории инструментов">
<UButton v-for="filter in filters" :key="filter.value" :color="category===filter.value?'primary':'neutral'" :variant="category===filter.value?'solid':'outline'" :aria-pressed="category===filter.value" @click="category=filter.value">{{filter.label}}</UButton>
</div>
<Transition name="catalog-filter" mode="out-in">
<div :key="category" class="mt-7 grid gap-6 md:grid-cols-2 xl:grid-cols-3">
<article v-for="tool in cards" :key="tool.id" class="tool-card relative flex min-h-64 flex-col overflow-hidden rounded-xl border border-default bg-default p-6">
<div aria-hidden="true" class="card-art pointer-events-none" :class="'card-art-'+tool.id">
  <div v-if="tool.id === 'transport'" class="transport-art">
    <div class="transport-sheet">
      <svg viewBox="0 0 240 160" role="img" aria-label="Маршрут поставки: автомобильный и железнодорожный участки">
        <rect x="6" y="6" width="228" height="148" rx="10" fill="#fffdf8" stroke="#c9b797" />
        <path d="M16 45H224M16 85H224M16 125H224M48 12V148M112 12V148M176 12V148" stroke="#efe3cd" stroke-width="6" />
        <path d="M32 132 C65 132 77 103 110 96" fill="none" stroke="#c26a2d" stroke-width="3.5" stroke-linecap="round" stroke-dasharray="8 6" />
        <path d="M110 96 C149 88 175 70 208 34" fill="none" stroke="#8a5a33" stroke-width="3.5" stroke-linecap="round" />
        <circle cx="32" cy="132" r="8" fill="#ffffff" stroke="#b45a1b" stroke-width="3" />
        <circle cx="32" cy="132" r="3" fill="#b45a1b" />
        <circle cx="208" cy="34" r="8" fill="#ffffff" stroke="#8a5a33" stroke-width="3" />
        <circle cx="208" cy="34" r="3" fill="#8a5a33" />
        <g>
          <rect x="58" y="112" width="26" height="13" rx="3" fill="#b45a1b" />
          <rect x="84" y="117" width="11" height="8" rx="2" fill="#b45a1b" />
          <circle cx="66" cy="128" r="3.5" fill="#5b4632" />
          <circle cx="87" cy="128" r="3.5" fill="#5b4632" />
        </g>
        <g>
          <rect x="150" y="52" width="34" height="15" rx="4" fill="#8a5a33" />
          <path d="M156 59h22M156 63h22" stroke="#fff3e2" stroke-width="2.5" stroke-linecap="round" />
          <circle cx="159" cy="70" r="3.5" fill="#5b4632" />
          <circle cx="175" cy="70" r="3.5" fill="#5b4632" />
        </g>
        <circle cx="110" cy="96" r="5" fill="#fffdf8" stroke="#8a5a33" stroke-width="2" />
        <rect x="24" y="18" width="52" height="7" rx="3.5" fill="#d8c6a4" />
        <rect x="24" y="30" width="36" height="6" rx="3" fill="#e6d7ba" />
      </svg>
    </div>
  </div>
  <div v-if="tool.id === 'kp'" class="kp-art"><div class="kp-document"><b>КП</b><i></i><i></i><i></i></div><div class="kp-sheet"><div class="kp-grid"></div><b>XLSX</b></div></div>
  <div v-if="tool.id === 'supplier-approval'" class="approval-art">
    <div class="approval-letter"><div class="approval-letter-heading"></div><div class="approval-letter-lines"></div><div class="approval-letter-grid"></div></div>
    <div class="approval-stamp"><UIcon name="i-lucide-check-circle-2" class="approval-check"/><span>Согласовано</span><i></i></div>
  </div>
  <div v-if="tool.id === 'pd'" class="pd-art">
    <div class="pd-art-sheet">
      <span class="pd-art-heading"></span>
      <span class="pd-art-lines"></span>
      <span class="pd-art-table"></span>
    </div>
    <div class="pd-art-styles"><b>Aa</b><span></span><span></span></div>
  </div>
</div>
<UIcon :name="tool.icon" class="relative mb-5 size-10 text-primary" />
<p v-if="tool.id==='supplier-approval'" class="relative z-[2] mb-1 text-xs font-medium text-muted">Тестовая версия</p>
<h2 class="relative text-xl font-bold text-highlighted">{{tool.title}}</h2>
<p class="relative mb-6 mt-2 max-w-sm text-sm leading-relaxed text-muted">{{tool.description}}</p>
<HolidayDecor placement="card" :tool="tool.id"/>
<RouterLink :to="'/'+tool.id" :aria-label="'Открыть: '+tool.title" class="tool-link" />
</article>
</div>
</Transition>
<p v-if="!cards.length" class="py-16 text-center text-muted">Инструменты не найдены. Попробуйте другой запрос.</p>

</section>
</template>
<style scoped>
.tool-card { transition:transform 160ms ease,border-color 160ms ease,box-shadow 160ms ease; }
.catalog-filter-enter-active,.catalog-filter-leave-active { transition:opacity 150ms ease; }
.catalog-filter-enter-from,.catalog-filter-leave-to { opacity:0; }
.tool-card:hover,.tool-card:focus-within { border-color:var(--ui-primary); box-shadow:0 6px 18px #1013150b; transform:translateY(-2px); }
.tool-link::after { content:''; position:absolute; inset:0; border-radius:12px; }
.tool-link:focus-visible { outline:none; }
.tool-card:has(.tool-link:focus-visible) { outline:2px solid var(--ui-primary); outline-offset:3px; }
.card-art { position:absolute;inset:0 0 0 32%;container-type:size;overflow:hidden;opacity:.85;background:#f1f2f1;clip-path:polygon(32% 0,100% 0,100% 100%,0 100%);mask-image:linear-gradient(to right,transparent,black 42%); }
.card-art::before { content:'';position:absolute;right:-10px;top:50%;transform:translateY(-50%);width:max(100cqw,100cqh);aspect-ratio:1;background-image:url('/catalog/illustrations-extended.png');background-repeat:no-repeat;background-size:200% 200%;background-position:var(--art-position); }
.card-art-bookmarks { --art-position:0% 0%; }
.card-art-signatures { --art-position:100% 0%; }
.card-art-kac { --art-position:0% 100%; }
.card-art-trench { --art-position:100% 100%; }
.card-art-supplier-approval { background:linear-gradient(145deg,#f6f1e9,#efe1ce); }
.card-art-supplier-approval::before { content:none; }
.approval-art { position:absolute; width:clamp(170px,76cqw,245px); height:174px; top:50%; right:5%; transform:translateY(-50%); }
.approval-letter { position:absolute; inset:0 20% 5px 9%; padding:19px 15px; border:1px solid #bca583; border-radius:9px; background:#fffefa; transform:rotate(-7deg); box-shadow:0 9px 22px #59422120; }
.approval-letter-heading { width:80%; height:9px; border-radius:3px; background:#8b5a35; }
.approval-letter-lines { height:32px; margin-top:11px; background:repeating-linear-gradient(to bottom,#b8aa99 0 4px,transparent 4px 11px); }
.approval-letter-grid { height:59px; margin-top:11px; border:1px solid #b6a48e; background:linear-gradient(#e9d8bf 0 12px,transparent 12px),repeating-linear-gradient(0deg,transparent 0 14px,#c3b39f 14px 15px),repeating-linear-gradient(90deg,transparent 0 32px,#c3b39f 32px 33px); }
.approval-stamp { position:absolute; right:0; bottom:10px; padding:10px 12px; width:126px; background:#fffefa; border:1px solid #bca583; border-radius:9px; color:#37714b; box-shadow:0 8px 18px #59422120; transform:rotate(7deg); text-align:center; }
.approval-stamp .approval-check { display:block; width:32px; height:32px; margin:0 auto 5px; }
.approval-stamp span { display:block; font-size:11px; font-weight:700; }
.approval-stamp i { display:block; border-bottom:1px solid #9db5a1; margin:8px 8px 2px; }
.card-art-kp { background:linear-gradient(145deg,#f3f5f2,#deede1); }
.card-art-kp::before { content:none; }
.kp-art {position:absolute; width:clamp(170px,76cqw,245px); height:174px; top:50%; right:5%; transform:translateY(-50%);}
.kp-document,.kp-sheet {position:absolute; background:#fff; border:1px solid #aebcb1; border-radius:9px; box-shadow:0 10px 24px #00000012;}
.kp-document {width:112px;height:143px;left:8px;top:3px;transform:rotate(-5deg);padding:16px; color:#843f31;}
.kp-document i {display:block;height:5px;border-radius:4px;background:#d3d6d5;margin-top:12px;}
.kp-sheet {width:135px;height:139px;right:4px;bottom:2px;transform:rotate(5deg);padding:12px;color:#36734e;}
.kp-grid {height:89px;border:1px solid #a4b9ab;background:linear-gradient(#72a985 0 15px,transparent 15px),repeating-linear-gradient(0deg,transparent 0 16px,#c3d6c9 16px 17px),repeating-linear-gradient(90deg,transparent 0 30px,#c3d6c9 30px 31px);}
.kp-sheet b {display:block;text-align:center;margin-top:5px;}
.card-art-transport { background:linear-gradient(145deg,#f9f1e7,#f3d9bb); }
.card-art-transport::before { content:none; }
.transport-art { position:absolute; width:clamp(180px,80cqw,255px); top:50%; right:5%; transform:translateY(-50%); }
.transport-sheet { background:#fffdf8; border:1px solid #c9b797; border-radius:10px; box-shadow:0 10px 24px #00000014; padding:8px; transform:none; }
.transport-sheet svg { display:block; width:100%; height:auto; }
.card-art-pd { background: linear-gradient(145deg, #f4f5f4 12%, #e5eef8 72%, #d7e5f5); }
.card-art-pd::before { content:none; }
.pd-art { position:absolute; width:clamp(170px, 76cqw, 245px); height:174px; top:50%; right:5%; transform:translateY(-50%); }
.pd-art-sheet,.pd-art-styles { position:absolute; background:#fff; border:1px solid #748699; box-shadow:0 6px 12px #343b3f18; }
.pd-art-sheet { inset:2px 18% 0 15%; padding:21px 16px 16px; border-radius:10px; transform:rotate(-8deg); }
.pd-art-sheet span { display:block; }
.pd-art-heading { width:73%; height:9px; border-radius:3px; background:#215a9f; }
.pd-art-lines { margin-top:12px; height:37px; background:repeating-linear-gradient(to bottom,#687582 0 5px,transparent 5px 12px); }
.pd-art-table { margin-top:12px; height:49px; border:1px solid #687582; border-radius:3px; background:linear-gradient(#d6e5f8 0 13px,transparent 13px),repeating-linear-gradient(to bottom,transparent 0 15px,#687582 15px 16px),linear-gradient(to right,transparent 48%,#687582 48% 49%,transparent 49%); }
.pd-art-styles { right:0; top:57px; width:34%; padding:9px 10px 12px; border-radius:8px; transform:rotate(7deg); }
.pd-art-styles b { display:block; margin-bottom:5px; color:#215a9f; font-size:26px; line-height:1.15; }
.pd-art-styles span { display:block; height:4px; background:#687582; border-radius:2px; margin-top:5px; }
.pd-art-styles span:last-child { width:65%; }

.card-art-signatures::before,.card-art-kac::before { right:-25px; }
.tool-card h2,.tool-card p { max-width:72%; }
.tool-card p { font-weight:600;color:var(--ui-text);text-shadow:0 1px 4px white,0 0 10px white; }
.tool-card::before { content:'';position:absolute;inset:0;background:linear-gradient(to right,white 0%,#ffffffed 38%,#ffffff70 65%,transparent 85%);z-index:1;pointer-events:none; }
.tool-card>h2,.tool-card>p,.tool-card>.tool-link,.tool-card>span { z-index:2; }
.tool-link::after { z-index:3; }
@media(max-width:600px){.tool-card h2,.tool-card p{max-width:85%}.card-art{opacity:.35}}
@media(prefers-reduced-motion:reduce){.tool-card,.catalog-filter-enter-active,.catalog-filter-leave-active{transition:none}.tool-card:hover{transform:none}}
</style>
