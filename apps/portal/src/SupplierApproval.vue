<script setup>
import { ref, computed, onMounted, watch } from 'vue'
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
  manifest.value=null; pdfs.value=[]; result.value=null;output.value=null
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
    manifest.value=data; pdfs.value=files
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

const overrides=ref({}), zone=ref(''), role=ref('Заместитель Главы города, начальник управления городского развития'), name=ref('')
const stages={unknown:'Требует уточнения',local:'Местный',foreign:'Иногородний'}
const sortedWarehouses=computed(()=>[...(result.value?.warehouses||[])].sort((a,b)=>Number((overrides.value[b.key]||b.status)==='unknown' || !!b.source)-Number((overrides.value[a.key]||a.status)==='unknown' || !!a.source)))
const unknown=computed(()=>result.value?.warehouses.filter(w=>(overrides.value[w.key]||w.status)==='unknown').length||0)
function read(file){return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);reader.onerror=reject;reader.readAsDataURL(file)})}
function choose(file){constructionRegion.value="";zoneOptions.value=[];zone.value="";xlsx.value=file;result.value=null;output.value=null;overrides.value={}}
function add(files){pdfs.value=[...pdfs.value,...Array.from(files).filter(f=>f.name.toLowerCase().endsWith('.pdf'))];output.value=null}
async function run(generate=false){
  busy.value=true;error.value='';output.value=null
  try{
    const body={mode:mode.value,xlsx:await read(xlsx.value),overrides:overrides.value,zone:zone.value,region:constructionRegion.value,role:role.value,name:name.value}
    if(mode.value==="marks" && manifest.value)body.manifest=manifest.value
    if(mode.value==="marks" && pdfs.value.length)body.pdfs=await Promise.all(pdfs.value.map(async f=>({name:f.name,data:await read(f)})))
    const response=await fetch('/supplier-approval/api/'+(generate?'generate':'analyze'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    const data=await response.json()
    if(!response.ok)throw Error(data.error||'Ошибка обработки.')
    if(generate)output.value=data;else {result.value=data;zoneOptions.value=data.zoneOptions||[];if(!zone.value && data.zone)zone.value=String(data.zone)}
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
          <UButton as="label" color="neutral" variant="outline" class="mt-3 cursor-pointer" icon="i-lucide-upload">Выбрать Excel<input type="file" accept=".xlsx" class="sr-only" @change="choose($event.target.files[0])" /></UButton>
        </div>
        <div v-if="mode==='marks'" class="rounded-lg border border-dashed border-accented p-5 text-center" @dragover.prevent @drop.prevent="add($event.dataTransfer.files)">
          <div class="flex justify-center"><UIcon name="i-lucide-files" class="size-8 text-primary"/></div>
          <p class="mt-2 font-semibold">Исходные КП (PDF)</p>
          <p class="mt-1 text-sm text-muted">{{pdfs.length}} файлов · PDF для нанесения отметок</p>
          <UButton as="label" color="neutral" variant="outline" class="mt-3 cursor-pointer" icon="i-lucide-upload">Выбрать PDF<input type="file" multiple accept=".pdf" class="sr-only" @change="add($event.target.files)"/></UButton>
          <ul class="mt-3 max-h-40 overflow-auto text-left text-sm"><li v-for="(file,i) in pdfs" :key="i" class="flex items-center justify-between gap-2 py-1">{{file.name}}<UButton icon="i-lucide-x" color="neutral" variant="ghost" size="xs" @click="pdfs.splice(i,1)"/></li></ul>
        </div>
        <div v-if="mode==='marks'" class="rounded-lg border border-default p-3"><p class="font-semibold text-sm">Комплект из «Обработки КП»</p><p class="text-sm text-muted mt-1">Выберите ранее обработанные КП. Документы и реквизиты загрузятся автоматически.</p><select v-model="packageId" :disabled="busy" class="mt-2 w-full rounded-md border border-default bg-default p-2 text-sm" @change="selectPackage"><option value="">Выбрать комплект</option><option v-for="pack in packages" :key="pack.id" :value="pack.id">{{pack.name}} · {{pack.count}} PDF · {{new Date(pack.created*1000).toLocaleDateString('ru-RU')}}</option></select><UButton size="sm" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :disabled="busy" @click="loadPackages">Обновить список</UButton></div>
        <div v-if="zoneInfo" class="flex items-center justify-between gap-2 text-sm text-muted"><span>Справочник: {{zoneInfo.regions}} субъектов · {{zoneInfo.zones}} зон</span><UButton size="xs" color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :disabled="busy" @click="loadZones(true)">Обновить</UButton></div>
        <label v-if="(result && !result.region) || constructionRegion" class="block text-sm font-medium">Регион строительства<select v-model="constructionRegion" class="mt-2 w-full rounded-md border border-default bg-default p-2 text-sm" @change="zone='';zoneOptions=[];result=null;output=null;overrides={}"><option value="">Автоматически</option><option v-for="r in zoneInfo?.regionOptions||[]" :key="r" :value="r">{{r}}</option></select><p class="mt-1 text-xs text-muted">В старой форме КАЦ регион может отсутствовать. Укажите его только в этом случае.</p></label>
        <label v-if="result?.zoneRequired" class="block text-sm font-medium">Ценовая зона<select v-model="zone" class="mt-2 w-full rounded-md border border-default bg-default p-2 text-sm" :disabled="!zoneOptions.length" @change="result=null;output=null;overrides={}"><option value="">Автоматически</option><option v-for="z in zoneOptions" :key="z.number" :value="String(z.number)">{{z.label}} — {{z.center}}</option></select><p class="mt-1 text-xs text-muted">Регион разделён на несколько зон. Уточните значение, отсутствующее в КАЦ.</p></label>
      </div>
      <template #footer><div class="flex justify-between items-center"><span v-if="busy" class="flex items-center gap-2 text-sm text-muted"><UIcon name="i-lucide-loader-circle" class="animate-spin size-5"/>Обработка документов</span><span v-else/><UButton size="lg" :disabled="!xlsx || busy || (mode==='marks' && !pdfs.length)" icon="i-lucide-search" @click="run()">Проверить поставщиков</UButton></div></template>
    </UCard>
    <UCard>
      <template #header><h2 class="text-xl font-semibold">Что формируется</h2></template>
      <div class="space-y-5"><div v-if="mode==='table'"><div class="flex items-center gap-2 font-semibold"><UIcon name="i-lucide-file-text" class="size-5 text-primary"/>Таблица Word</div><p class="mt-2 text-sm text-muted">Группировка ресурсов по составу поставщиков и выбранному предложению. Включаются группы с иногородними складами.</p></div>
      <div v-if="mode==='marks'"><div class="flex items-center gap-2 font-semibold"><UIcon name="i-lucide-file-check" class="size-5 text-primary"/>КП с отметкой «Согласовано»</div><p class="mt-2 text-sm text-muted">Блок на каждой подходящей странице, проверка свободного места и существующих отметок.</p></div>
      <div v-if="mode==='table'" class="border-t border-default pt-4"><h3 class="flex items-center gap-2 font-semibold"><UIcon name="i-lucide-list-checks" class="size-5 text-primary"/>Требования к КАЦ</h3><ul class="mt-3 space-y-2 text-sm text-muted"><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Готовая сводная таблица конъюнктурного анализа цен (.xlsx).</li><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Регион строительства и ценовая зона, если субъект разделён на зоны.</li><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Номера и наименования ресурсов, поставщики, ИНН и КПП.</li><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Населённый пункт склада по каждому предложению; при необходимости укажите район или полный адрес.</li><li class="flex gap-2"><UIcon name="i-lucide-check" class="size-4 shrink-0 text-primary"/>Выбранное предложение выделено полужирным.</li></ul></div>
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
    <template #footer><div class="flex justify-end"><UButton :disabled="busy || !result.region || result.zoneRequired" icon="i-lucide-file-check" @click="run(true)">{{mode==='table'?'Сформировать Word':'Нанести отметки'}}</UButton></div></template>
  </UCard>
  <UCard v-if="output" class="mt-6"><template #header><h2 class="text-xl font-semibold">Готовые документы</h2></template>
    <div class="flex flex-wrap gap-3"><UButton v-if="output.docx" icon="i-lucide-download" @click="download(output.docx,'Согласование поставщиков.docx','application/vnd.openxmlformats-officedocument.wordprocessingml.document')">Скачать Word</UButton><UButton v-if="mode==='marks'" icon="i-lucide-file-archive" color="neutral" variant="outline" @click="download(output.zip,'Согласование поставщиков.zip','application/zip')">Скачать PDF (ZIP)</UButton></div>
    <ul class="mt-4 text-sm divide-y divide-default"><li v-for="item in output.report" :key="item.name" class="py-2">{{item.name}} — {{item.error || `Добавлено: ${item.added}, уже есть: ${item.existing}, требуют проверки: ${item.review}`}}</li></ul>
    <ul class="mt-3 text-sm text-muted"><li v-for="warning in output.warnings" :key="warning">{{warning}}</li></ul>
  </UCard>
</section>
</template>
