<script setup>
import { ref, computed, onUnmounted, onMounted, watch, nextTick } from 'vue'
import { useRoute } from 'vue-router'
const mode=ref("table"), zoneOptions=ref([]), constructionRegion=ref('')
const xlsx=ref(null), pdfs=ref([]), result=ref(null), output=ref(null), error=ref(''), busy=ref(false)
const manifest=ref(null), packages=ref([]), packageId=ref('')
const route=useRoute()
function changeMode(value){mode.value=value;result.value=null;output.value=null;error.value="";overrides.value={}}
async function loadPackages(){
  try{
    const response=await fetch('/kp/api/approval-packages',{cache:'no-store'})
    if(!response.ok)throw Error('Не удалось загрузить сохранённые комплекты КП.')
    packages.value=(await response.json()).packages
    if(route.query.package && packages.value.some(p=>p.id===route.query.package)){
      changeMode("marks")
      packageId.value=route.query.package
      await selectPackage()
    }
  }catch(e){error.value=e.message}
}
async function selectPackage(){
  if(!packageId.value){manifest.value=null; pdfs.value=[]; result.value=null;output.value=null}
  if(!packageId.value)return
  busy.value=true
  try{
    const base='/kp/api/approval-packages/'+encodeURIComponent(packageId.value)
    const response=await fetch(base,{cache:'no-store'})
    if(!response.ok)throw Error('Комплект КП недоступен.')
    const data=await response.json()
    const files=[]
    for(const doc of data.documents){
      const r=await fetch(base+'/pdf/'+doc.index)
      if(!r.ok)throw Error('Не удалось получить '+doc.filename)
      files.push(new File([await r.blob()],doc.filename,{type:'application/pdf'}))
    }
    const docs=manifest.value?.documents||[]
    manifest.value={schema:1,documents:[...docs,...data.documents]}
    pdfs.value=[...pdfs.value,...files]
  }catch(e){error.value=e.message}finally{busy.value=false}
}
const zoneInfo=ref(null)
async function loadZones(update=false){
  try{
    const response=await fetch('/supplier-approval/api/zones'+(update?'/update':''),update?{method:'POST'}:{cache:'no-store'})
    if(!response.ok)throw Error('Не удалось обновить справочник. Сохранена предыдущая версия.')
    zoneInfo.value=await response.json()
  }catch(e){error.value=e.message}
}
onMounted(()=>{loadPackages();loadZones()})
watch(()=>route.query.package,()=>{if(route.params.tool==='supplier-approval')loadPackages()})

const overrides=ref({}), zone=ref(''), role=ref('Заместитель Главы города, начальник управления городского развития'), name=ref('Н.Ю. Хаблюк')
const stages={unknown:'Требует уточнения',local:'Местный',foreign:'Иногородний'}
const sortedWarehouses=computed(()=>[...(result.value?.warehouses||[])].sort((a,b)=>Number((overrides.value[b.key]||b.status)==='unknown' || !!b.source)-Number((overrides.value[a.key]||a.status)==='unknown' || !!a.source)))
const unknown=computed(()=>result.value?.warehouses.filter(w=>(overrides.value[w.key]||w.status)==='unknown').length||0)
const choices=ref([]), previewName=ref(''), changed=ref(false)
const previewIndex=ref(null), previewPage=ref(1), previewPages=ref(0), previewCanvas=ref(null)
const linkedCount=ref(0), linkWarning=ref('')
const reuseRecords=ref(true)
let resolvedManifest=null
async function findSavedRecords(files){
  if(!reuseRecords.value){
    const runId=Array.from(crypto.getRandomValues(new Uint8Array(16)), byte=>byte.toString(16).padStart(2,'0')).join('')
    resolvedManifest={schema:1,documents:[],freshRun:runId}
    return resolvedManifest
  }
  const docs=[...(manifest.value?.documents||[])]
  linkWarning.value=''
  const hashes=new Set()
  if(globalThis.crypto?.subtle){
    for(const file of files){
      const digest=await crypto.subtle.digest('SHA-256',await file.arrayBuffer())
      hashes.add(Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join(''))
    }
  }
  const list=await fetch('/kp/api/approval-packages',{cache:'no-store'}).then(r=>{
    if(!r.ok)throw Error('Сохранённые реквизиты недоступны.')
    return r.json()
  }).catch(()=>{linkWarning.value='Не удалось получить сохранённые реквизиты. Проверяю текст PDF.';return {packages:[]}})
  for(const entry of list.packages||[]){
    try{
      const r=await fetch('/kp/api/approval-packages/'+encodeURIComponent(entry.id),{cache:'no-store'})
      if(!r.ok)throw Error()
      docs.push(...((await r.json()).documents||[]))
    }catch{linkWarning.value='Не все сохранённые комплекты доступны. Проверяю доступные реквизиты и текст PDF.'}
  }
  // The backend verifies SHA-256 against the bytes of each uploaded PDF.
  const distinct=new Map()
  for(const doc of docs){
    if(!doc.sha256 || !doc.suppliers?.length || (hashes.size && !hashes.has(doc.sha256)))continue
    const key=doc.sha256+'|'+JSON.stringify(doc.suppliers)
    if(!distinct.has(key))distinct.set(key,doc)
  }
  resolvedManifest={schema:1,documents:[...distinct.values()]}
  return resolvedManifest
}
const kept=ref({})
function proposalIssue(item){
  if(item.error) return 'Ошибка проверки'
  if(item.status==='unknown' && item.review) return 'Неоднозначное соответствие КАЦ'
  if(item.review) return 'Требуется проверка страниц'
  return ''
}
const markedPlan=computed(()=>(result.value?.plan||[]).map((item,i)=>({item,i}))
  .sort((a,b)=>Number(!!proposalIssue(b.item))-Number(!!proposalIssue(a.item))))
const flaggedProposals=computed(()=>markedPlan.value.filter(({item,i})=>!excluded.value.has(i) && proposalIssue(item)).length)
const duplicateGroups=computed(()=>result.value?.duplicates?.groups||[])
const pendingDuplicates=computed(()=>duplicateGroups.value.some((group,g)=>kept.value[g]!==-1 && !group.indices.includes(kept.value[g])))
const excluded=computed(()=>{
  const ids=new Set()
  duplicateGroups.value.forEach(({indices},g)=>{
    if(indices.includes(kept.value[g])) for(const i of indices) if(i!==kept.value[g]) ids.add(i)
  })
  return ids
})
function closePreview(){
  previewIndex.value=null
  previewPages.value=0
}
onUnmounted(closePreview)
function invalidate(){
  changed.value=true
  output.value=null
  closePreview()
}
watch([role,name,overrides],invalidate,{deep:true})
watch([pdfs,xlsx,mode,reuseRecords],()=>{
  kept.value={}
  resolvedManifest=null
  linkedCount.value=0
  linkWarning.value=''
  choices.value=pdfs.value.map(()=>({action:'auto',position:'auto',placements:{}}))
  result.value=null
  invalidate()
},{deep:true})
const previewDetail=ref(null)
const canPlace=computed(()=>previewDetail.value?.state==='added' ||
  (previewDetail.value?.state==='review' && /свободн|место занято/.test(previewDetail.value.message)))
async function placeMark(event){
  if(busy.value || !canPlace.value)return
  const i=previewIndex.value
  const page=previewPage.value
  const positions=choices.value[i].placements
  if(event){
    const box=event.currentTarget.getBoundingClientRect()
    positions[page]={x:(event.clientX-box.left)/box.width,y:(event.clientY-box.top)/box.height}
  }else delete positions[page]
  changed.value=true
  output.value=null
  await showPdf(i,page)
}
async function showPdf(i,page=1){
  busy.value=true
  error.value=''
  try{
    const f=pdfs.value[i]
    const body={mode:'marks',xlsx:await read(xlsx.value),manifest:resolvedManifest||await findSavedRecords([f]),role:role.value,name:name.value,
      region:manualRegion.value,zone:zone.value,overrides:overrides.value,choices:{0:choices.value[i]},
      preview_page:page,pdfs:[{name:f.webkitRelativePath||f.name,data:await read(f)}]}
    const r=await fetch('/supplier-approval/api/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    if(!r.ok)throw Error((await r.json()).error||'Не удалось открыть PDF')
    const data=await r.json()
    const bitmap=await createImageBitmap(new Blob([Uint8Array.from(atob(data.image),c=>c.charCodeAt(0))],{type:'image/png'}))
    previewDetail.value=data.detail
    previewName.value=f.name
    previewIndex.value=i
    previewPage.value=data.page
    previewPages.value=data.pages
    await nextTick()
    if(previewCanvas.value){
      previewCanvas.value.width=bitmap.width
      previewCanvas.value.height=bitmap.height
      previewCanvas.value.getContext('2d').drawImage(bitmap,0,0)
    }
    bitmap.close()
  }catch(e){error.value=e.message}finally{busy.value=false}
}
function read(file){return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=reject;reader.readAsDataURL(file)})}
const titleData=ref(null)
const readingTitle=ref(false)
const manualRegion=computed(()=>constructionRegion.value===titleData.value?.region ? '' : constructionRegion.value)
function resetLocation(){
  result.value=null
  output.value=null
  overrides.value={}
  invalidate()
}
function selectRegion(){
  resetLocation()
  zoneOptions.value=titleData.value?.options[constructionRegion.value] || []
  zone.value=manualRegion.value ? '' : String(titleData.value?.zone || '')
  if(zoneOptions.value.length===1)zone.value=String(zoneOptions.value[0].number)
}
async function choose(file){
  if(!file || busy.value)return
  xlsx.value=file
  titleData.value=null
  constructionRegion.value=''
  selectRegion()
  readingTitle.value=true
  error.value=''
  try{
    const response=await fetch('/supplier-approval/api/title',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({xlsx:await read(file)})
    })
    const data=await response.json()
    if(file!==xlsx.value)return
    if(!response.ok)throw Error(data.error || 'Не удалось прочитать титул КАЦ.')
    titleData.value=data
    constructionRegion.value=data.region || ''
    selectRegion()
  }catch(e){
    if(file===xlsx.value)error.value=e.message
  }finally{
    if(file===xlsx.value)readingTitle.value=false
  }
}
function add(files){pdfs.value=[...pdfs.value,...Array.from(files).filter(f=>f.name.toLowerCase().endsWith('.pdf'))];output.value=null}
async function run(generate=false){
  busy.value=true;error.value='';output.value=null
  try{
    const body={mode:mode.value,xlsx:await read(xlsx.value),overrides:overrides.value,zone:zone.value,region:manualRegion.value,role:role.value,name:name.value}
    if(generate && pendingDuplicates.value)throw Error('Выберите, какие копии КП оставить.')
    const selected=pdfs.value.map((file,i)=>({file,choice:choices.value[i]})).filter((_,i)=>!generate || !excluded.value.has(i))
    body.choices={...selected.map(item=>item.choice)};body.preview=!generate
    if(mode.value==="marks")body.manifest=generate&&resolvedManifest?resolvedManifest:await findSavedRecords(selected.map(v=>v.file))
    if(mode.value==="marks" && pdfs.value.length)body.pdfs=await Promise.all(selected.map(async ({file:f})=>({name:f.webkitRelativePath||f.name,data:await read(f)})))
    const response=await fetch('/supplier-approval/api/'+(generate?'generate':'analyze'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    const data=await response.json()
    if(!response.ok)throw Error(data.error||'Ошибка обработки.')
    if(generate)output.value=data;else {changed.value=false;result.value=data;linkedCount.value=data.linkedCount||0;zoneOptions.value=data.zoneOptions||[];if(!zone.value && data.zone)zone.value=String(data.zone)}
  }catch(e){error.value=e.message}finally{busy.value=false}
}
function download(data,name,mime){const bytes=Uint8Array.from(atob(data),c=>c.charCodeAt(0));const url=URL.createObjectURL(new Blob([bytes],{type:mime}));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
</script>
<template>
<section class="mx-auto w-full max-w-[1440px] px-4 py-6 sm:px-8 sm:py-10">
  <UButton to="/" icon="i-lucide-arrow-left" color="neutral" variant="ghost">Все инструменты</UButton>
  <div class="mt-5 flex flex-wrap items-center gap-3"><h1 class="text-4xl font-bold tracking-tight text-highlighted">Согласование поставщиков</h1><span class="text-sm font-medium text-muted">Тестовая версия</span></div>
  <p class="mt-3 text-muted">Подготовьте таблицу для заказчика и отметки «Согласовано» на КП иногородних поставщиков.</p>
  <div class="mt-6 flex flex-wrap gap-2">
    <UButton icon="i-lucide-file-text" :color="mode==='table'?'primary':'neutral'" :variant="mode==='table'?'solid':'outline'" :disabled="busy" @click="changeMode('table')">Таблица Word</UButton>
    <UButton icon="i-lucide-file-check" :color="mode==='marks'?'primary':'neutral'" :variant="mode==='marks'?'solid':'outline'" :disabled="busy" @click="changeMode('marks')">Отметки «Согласовано»</UButton>
  </div>
  <div class="mt-6 grid items-start gap-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
    <UCard>
      <template #header><h2 class="text-xl font-semibold">Исходные документы</h2></template>
      <div class="space-y-5">
        <div class="rounded-lg border border-dashed border-accented p-5 text-center" @dragover.prevent @drop.prevent="choose($event.dataTransfer.files[0])">
          <div class="flex justify-center"><UIcon name="i-lucide-file-spreadsheet" class="size-8 text-primary"/></div>
          <p class="mt-2 font-semibold">{{xlsx?.name || 'Загрузите готовую КАЦ (Excel)'}}</p>
          <UButton as="label" color="neutral" variant="outline" class="mt-3 cursor-pointer" icon="i-lucide-upload">Выбрать Excel<input type="file" accept=".xlsx" class="sr-only" @change="choose($event.target.files[0]); $event.target.value=''" /></UButton>
        </div>
        <div v-if="mode==='marks'" class="rounded-lg border border-dashed border-accented p-5 text-center" @dragover.prevent @drop.prevent="add($event.dataTransfer.files)">
          <div class="flex justify-center"><UIcon name="i-lucide-files" class="size-8 text-primary"/></div>
          <p class="mt-2 font-semibold">Исходные КП (PDF)</p>
          <p class="mt-1 text-sm text-muted">{{pdfs.length}} файлов · PDF для нанесения отметок</p>
          <UButton as="label" color="neutral" variant="outline" class="mt-3 cursor-pointer" icon="i-lucide-upload">Выбрать PDF<input type="file" multiple accept=".pdf" class="sr-only" @change="add($event.target.files)"/></UButton>
          <UButton as="label" color="neutral" variant="outline" class="ml-2 mt-3 cursor-pointer" icon="i-lucide-folder-open">Выбрать папку<input type="file" multiple webkitdirectory class="sr-only" @change="add($event.target.files)"/></UButton>
          <ul class="mt-3 max-h-40 overflow-auto text-left text-sm"><li v-for="(file,i) in pdfs" :key="i" class="flex items-center justify-between gap-2 py-1">{{file.name}}<UButton icon="i-lucide-x" color="neutral" variant="ghost" size="xs" @click="pdfs.splice(i,1)"/></li></ul>
        </div>
        <div v-if="mode==='marks'" class="space-y-1">
          <USwitch v-model="reuseRecords" :disabled="busy" label="Использовать ранее распознанные реквизиты КП" />
          <p class="text-sm text-muted">{{ reuseRecords ? 'Для знакомых PDF используем сохранённые ИНН и КПП.' : 'Проверим PDF заново. Если текст и сканы не помогут определить поставщика, обратимся к ИИ.' }}</p>
        </div>
        <div v-if="mode==='marks'" class="rounded-lg border border-default p-3"><p class="font-semibold text-sm">Комплект из «Обработки КП»</p><p class="text-sm text-muted mt-1">Выбирайте комплекты по очереди. PDF добавятся в общий список.</p><select v-model="packageId" :disabled="busy" class="mt-2 w-full rounded-md border border-default bg-default p-2 text-sm" @change="selectPackage"><option value="">Очистить комплекты</option><option v-for="pack in packages" :key="pack.id" :value="pack.id">{{pack.name}} · {{pack.count}} PDF · {{new Date(pack.created*1000).toLocaleDateString('ru-RU')}}</option></select><UButton size="sm" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :disabled="busy" @click="loadPackages">Обновить список</UButton></div>
        <div v-if="zoneInfo" class="flex items-center justify-between gap-2 text-sm text-muted"><span>Справочник: {{zoneInfo.regions}} субъектов · {{zoneInfo.zones}} зон</span><UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :disabled="busy" @click="loadZones(true)">Обновить</UButton></div>
        <p v-if="readingTitle" role="status" class="text-sm text-muted">Читаю титул КАЦ…</p>
        <div v-if="titleData" class="space-y-3">
          <label class="block text-sm font-medium">Регион строительства
            <select v-model="constructionRegion" :disabled="busy" class="mt-2 w-full rounded-md border border-default bg-default p-2 text-sm" @change="selectRegion">
              <option value="" disabled>Выберите регион строительства</option>
              <option v-for="r in Object.keys(titleData.options).sort((a,b)=>a.localeCompare(b,'ru'))" :key="r" :value="r">{{r[0].toUpperCase()+r.slice(1)}}</option>
            </select>
          </label>
          <p v-if="!constructionRegion" role="alert" class="text-sm text-warning">В КАЦ не найден регион. Выберите его выше или включите титул КА при выгрузке из сметной программы.</p>
          <p v-else class="text-xs text-muted">{{manualRegion ? 'Регион выбран вручную.' : 'Регион заполнен из КАЦ.'}}</p>
          <label v-if="zoneOptions.length>1" class="block text-sm font-medium">Ценовая зона
            <select v-model="zone" :disabled="busy" class="mt-2 w-full rounded-md border border-default bg-default p-2 text-sm" @change="resetLocation">
              <option value="" disabled>Выберите зону строительства</option>
              <option v-for="z in zoneOptions" :key="z.number" :value="String(z.number)">{{z.label || 'Зона '+z.number}} {{z.center}}</option>
            </select>
          </label>
        </div>
      </div>
      <template #footer><div class="flex justify-between items-center"><span v-if="busy" class="flex items-center gap-2 text-sm text-muted"><UIcon name="i-lucide-loader-circle" class="animate-spin size-5"/>Обработка документов</span><span v-else/><UButton size="lg" :disabled="!xlsx || busy || readingTitle || !constructionRegion || (zoneOptions.length>1 && !zone) || (mode==='marks' && !pdfs.length)" icon="i-lucide-search" @click="run()">Проверить поставщиков</UButton></div></template>
    </UCard>
    <UCard>
      <template #header><h2 class="text-xl font-semibold">Что формируется</h2></template>
      <div class="space-y-5"><div v-if="mode==='table'"><div class="flex items-center gap-2 font-semibold"><UIcon name="i-lucide-file-text" class="size-5 text-primary"/>Таблица Word</div><p class="mt-2 text-sm text-muted">Группировка ресурсов по составу поставщиков и выбранному предложению. Включаются группы с иногородними складами.</p></div>
      <div v-if="mode==='marks'"><div class="flex items-center gap-2 font-semibold"><UIcon name="i-lucide-file-check" class="size-5 text-primary"/>КП с отметкой «Согласовано»</div><p class="mt-2 text-sm text-muted">На каждой подходящей странице проверяем согласование заказчика. Печать или согласование поставщика его не заменяет.</p></div>
      <div v-if="mode==='table'" class="border-t border-default pt-4"><h3 class="flex items-center gap-2 font-semibold"><UIcon name="i-lucide-list-checks" class="size-5 text-primary"/>Требования к КАЦ</h3><ul class="mt-3 space-y-2 text-sm text-muted"><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Готовая сводная таблица конъюнктурного анализа цен (.xlsx).</li><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Регион и ценовая зона берутся из титула КАЦ. Пропущенные значения можно выбрать вручную.</li><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Номера и наименования ресурсов, поставщики, ИНН и КПП.</li><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Населённый пункт склада по каждому предложению; при необходимости укажите район или полный адрес.</li><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Выбранное предложение выделено полужирным.</li></ul></div>
      <label v-if="mode==='marks'" class="block text-sm font-medium">Должность согласующего<UTextarea v-model="role" class="mt-2 w-full"/></label>
      <label v-if="mode==='marks'" class="block text-sm font-medium">ФИО согласующего<UInput v-model="name" class="mt-2 w-full"/></label></div>
    </UCard>
  </div>
  <UAlert v-if="error" color="error" class="mt-6" :description="error"/>
  <UCard v-if="result" class="mt-6">
    <template #header><h2 class="text-xl font-semibold">Результат проверки</h2><p class="mt-1 text-sm text-muted">Объект строительства: {{result.region || 'Регион не определён'}}{{result.zone ? ' · Ценовая зона '+result.zone : ''}} · {{result.resourceCount}} ресурсов · {{result.groups.length}} групп</p></template>
    <p v-if="result.regionSource" class="mt-2 text-sm text-muted">{{result.regionSource}} {{result.objectAddress}}</p>
    <UAlert v-if="!result.region" color="warning" description="В старой форме КАЦ отсутствует регион строительства. Выберите его в исходных данных или загрузите конечный КАЦ." class="mb-3"/>
    <UAlert v-if="result.zoneRequired" color="warning" description="В КАЦ отсутствует или неверно указана ценовая зона для региона с несколькими зонами. Уточните её и повторите проверку." class="mb-3"/>
    <UAlert v-if="unknown && result.region && !result.zoneRequired" color="warning" :description="`Требуют уточнения: ${unknown}. Они расположены первыми в списке.`"/>
    <div class="mt-4 max-h-80 overflow-auto divide-y divide-default"><div v-for="w in sortedWarehouses" :key="w.key" class="flex items-center justify-between gap-4 py-2"><div class="min-w-0"><p class="text-sm font-medium">{{w.name}}</p><p class="mt-1 text-xs text-muted">{{w.region || 'Регион склада не определён'}} · {{w.zone ? 'Ценовая зона '+w.zone : 'Ценовая зона не определена'}}</p><p v-if="w.suppliers?.length" class="mt-1 text-xs text-muted">{{w.suppliers.join(' · ')}}</p><div v-if="(overrides[w.key] || w.status)==='unknown'" class="mt-1 text-xs text-muted"><p class="mt-1 text-warning">{{w.reason}}</p></div><p v-if="w.source" class="mt-1 text-xs text-muted">{{w.source}}</p></div><select class="rounded-md border border-default bg-default p-2 text-sm" :value="overrides[w.key] || w.status" @change="overrides[w.key]=$event.target.value;output=null"><option v-for="(label,key) in stages" :key="key" :value="key">{{label}}</option></select></div></div>
    <section v-if="mode==='marks' && result.plan" class="mt-5 border-t border-default pt-4">
      <h3 class="font-semibold">Проверка отметок · {{result.plan.length}} КП</h3>
      <p v-if="!result.plan.some(x => x.modelState)" class="mt-2 text-sm text-muted">Обращений к ИИ не было.</p>
      <p v-if="result.plan.some(x => x.modelState)" role="status" class="mt-2 text-sm font-medium">
        ИИ · Получено ответов {{ result.plan.filter(x => x.modelState === 'answered').length }} ·
        уточнено КП {{ result.plan.filter(x => x.requisiteSource === 'model').length }}
        <span v-if="result.plan.some(x => x.modelState === 'unavailable')" class="text-warning"> · Не удалось получить ответ для {{ result.plan.filter(x => x.modelState === 'unavailable').length }} КП. Использованы результаты локальной проверки.</span>
      </p>
      <p class="mt-2 text-sm text-muted"><span v-if="reuseRecords">Сохранённые реквизиты использованы для {{linkedCount}} из {{result.plan.length}} PDF.</span><span v-else>Проверено заново без сохранённых реквизитов.</span> По дополнительным признакам {{result.plan.filter(x=>x.requisiteSource==='evidence').length}} · Вне КАЦ {{result.plan.filter(x=>x.status==='outside').length}} · Уведомления {{result.plan.filter(x=>x.status==='information').length}} · Распознаны со сканов {{result.plan.filter(x=>x.requisiteSource==='scan').length}} КП, уточнены моделью {{result.plan.filter(x=>x.requisiteSource==='model').length}} КП.</p>
      <p v-if="linkWarning" class="mt-1 text-warning text-sm">{{linkWarning}}</p>
      <div v-if="duplicateGroups.length || result.duplicates?.pages.length || result.duplicates?.unreadable.length" class="my-4 space-y-3 rounded-lg border border-warning/40 p-4 text-sm">
        <h4 class="flex items-center gap-2 font-semibold"><UIcon name="i-lucide-copy-check" class="size-5 text-warning"/>Проверка повторов</h4>
        <p v-if="duplicateGroups.length">Выберите файл для каждой группы или оставьте все копии. Исходники сохранятся.</p>
        <fieldset v-for="(group,g) in duplicateGroups" :key="g" :disabled="busy" class="space-y-2 border-t border-default pt-2">
          <legend class="font-medium">Группа {{g+1}} · {{group.exact?'Файлы идентичны':'Совпадает содержимое страниц. Сверьте подписи и печати'}}</legend>
          <div v-for="i in group.indices" :key="i" class="flex flex-wrap items-center justify-between gap-2">
            <label class="flex flex-1 items-center gap-2 min-w-48 break-all"><input v-model="kept[g]" type="radio" :name="'keep-'+g" :value="i" @change="output=null">№ {{i+1}} · {{result.plan[i].name}}</label>
            <UButton size="xs" variant="outline" :disabled="busy" @click="showPdf(i)">Просмотр</UButton>
          </div>
          <label class="flex items-center gap-2"><input v-model="kept[g]" type="radio" :name="'keep-'+g" :value="-1" @change="output=null">Оставить все файлы группы</label>
        </fieldset>
        <p v-for="item in result.duplicates.pages" :key="item.index+'-'+item.pages[0]">{{result.plan[item.index].name}} · Похожие страницы {{item.pages.join(', ')}} внутри одного PDF. Проверьте вручную, все страницы сохранятся.</p>
        <p v-for="i in result.duplicates.unreadable" :key="i">Не удалось сравнить страницы {{result.plan[i].name}}. Проверено только полное совпадение файлов.</p>
        <p v-if="pendingDuplicates" class="font-medium text-warning">Чтобы продолжить, выберите, какие КП оставить.</p>
      </div>
      <p class="text-sm text-muted my-2">К выгрузке {{result.plan.length-excluded.size}} из {{result.plan.length}} PDF. В режиме «Авто» отметки добавляются только для иногородних складов. Проверьте спорные страницы и уже подписанные документы. КП вне КАЦ остаются без отметок. Ищем место внизу листа, затем вверху. Если места нет, откройте просмотр и укажите свободную область. Масштаб исходной страницы сохраняется. При выборе папки сохраняется её структура.</p>
      <p v-if="changed" class="text-sm text-warning">Настройки изменились. Обновите расчёт перед выгрузкой.</p>
      <UAlert v-if="flaggedProposals && !changed" class="my-3" color="warning" variant="subtle" icon="i-lucide-alert-triangle"
        :title="'Требуют внимания: '+flaggedProposals+' КП'"
        description="Проверьте несовпадения с КАЦ и спорные страницы в начале списка. При автоматической обработке новые отметки на неоднозначных КП не добавляются."/>
      <div class="max-h-96 overflow-auto divide-y divide-default">
        <div v-for="{item,i} in markedPlan" v-show="!excluded.has(i)" :key="i" class="py-3 flex flex-wrap gap-2 items-center text-sm">
          <div class="flex-1 min-w-48 break-words"><b>{{item.name}}</b>
            <p v-if="proposalIssue(item) && !changed" class="mt-1 font-medium text-warning">{{proposalIssue(item)}}</p>
            <p v-if="item.status==='unknown' && !item.review && !changed" class="mt-1 text-muted">Реквизиты не подтверждены. Существующие отметки сохранены.</p>
            <p :class="proposalIssue(item) && !changed ? 'text-warning' : 'text-muted'">{{item.error || item.reason}}</p>
            <p v-if="!item.error && !changed">Добавится {{item.added}} · Уже есть {{item.existing}} · Местные {{item.local}} · Пропуск {{item.skipped}}</p>
            <template v-if="!changed"><p v-for="d in item.details?.filter(x=>x.state==='review')" :key="d.page" class="text-warning">Стр. {{d.page}} · {{d.message}}</p></template>
          </div>
          <template v-if="choices[i] && !item.error">
            <select v-model="choices[i].action" aria-label="Действие с КП" class="rounded-md border border-default bg-default p-2" :disabled="busy" @change="invalidate"><option value="auto">Авто</option><option value="include">Иногородний</option><option value="skip">Пропустить</option></select>
            <select v-model="choices[i].position" aria-label="Расположение отметки" class="rounded-md border border-default bg-default p-2" :disabled="busy || choices[i].action==='skip'" @change="invalidate"><option value="auto">Свободное место</option><option value="top">Вверху</option><option value="middle">В середине</option><option value="bottom">Внизу</option></select>
            <UButton icon="i-lucide-eye" variant="outline" :disabled="busy" @click="showPdf(i,item.details?.find(d=>d.state==='review')?.page || 1)">Просмотр</UButton>
          </template>
        </div>
      </div>
      <div v-if="previewIndex!==null" class="fixed inset-0 z-50 bg-black/50 flex justify-center p-5" @click.self="closePreview">
        <div class="bg-default w-full max-w-4xl rounded-lg flex flex-col p-4 min-h-0">
          <div class="flex justify-between items-center gap-3 pb-3">{{previewName}}<UButton icon="i-lucide-x" @click="closePreview">Закрыть</UButton></div>
          <div class="flex justify-center items-center gap-3 pb-3">
            <UButton icon="i-lucide-chevron-left" variant="outline" :disabled="busy || previewPage===1" @click="showPdf(previewIndex,previewPage-1)"/>
            <span class="text-sm">Страница {{previewPage}} из {{previewPages}}</span>
            <UButton icon="i-lucide-chevron-right" variant="outline" :disabled="busy || previewPage===previewPages" @click="showPdf(previewIndex,previewPage+1)"/>
          </div>
          <div class="mb-2 flex flex-wrap items-center gap-2 text-sm">
            <span :class="previewDetail?.state==='review'?'text-warning':'text-muted'">{{previewDetail?.message}}</span>
            <span v-if="canPlace">Нажмите в центре свободного места для блока на этом листе.</span>
            <UButton v-if="choices[previewIndex]?.placements?.[previewPage]" size="xs" variant="outline" :disabled="busy" @click="placeMark(null)">Вернуть авторазмещение</UButton>
            <span v-if="busy">Проверяю страницу…</span>
            <span v-if="error" role="alert" class="text-error">{{error}}</span>
          </div>
          <div class="flex-1 overflow-auto bg-muted"><canvas ref="previewCanvas" :class="{'cursor-crosshair':canPlace && !busy}" @click="placeMark" aria-label="Предпросмотр КП" class="block mx-auto max-w-full h-auto"/></div>
        </div>
      </div>
    </section>
    <template #footer><div class="flex justify-end"><UButton v-if="mode==='marks' && changed" :disabled="busy" @click="run()">Обновить расчёт</UButton><UButton v-else :disabled="busy || pendingDuplicates || !result.region || result.zoneRequired" icon="i-lucide-file-check" @click="run(true)">{{mode==='table'?'Сформировать Word':'Нанести отметки'}}</UButton></div></template>
  </UCard>
  <UCard v-if="output" class="mt-6"><template #header><h2 class="text-xl font-semibold">Готовые документы</h2></template>
    <div class="flex flex-wrap gap-3"><UButton v-if="output.docx" icon="i-lucide-download" @click="download(output.docx,'Согласование поставщиков.docx','application/vnd.openxmlformats-officedocument.wordprocessingml.document')">Скачать Word</UButton><UButton v-if="mode==='marks'" icon="i-lucide-file-archive" color="neutral" variant="outline" @click="download(output.zip,'Согласование поставщиков.zip','application/zip')">Скачать PDF (ZIP)</UButton></div>
    <ul class="mt-4 text-sm divide-y divide-default"><li v-for="item in output.report" :key="item.name" class="py-2">
      <p>{{item.name}} — {{item.error || `Добавлено: ${item.added}, уже есть: ${item.existing}, требуют проверки: ${item.review}, пропущено: ${item.skipped}`}}</p>
      <p v-if="proposalIssue(item)" class="mt-1 text-warning">{{proposalIssue(item)}} · {{item.error || item.reason}}</p>
    </li></ul>
    <ul class="mt-3 text-sm text-muted"><li v-for="warning in output.warnings" :key="warning">{{warning}}</li></ul>
  </UCard>
</section>
</template>
