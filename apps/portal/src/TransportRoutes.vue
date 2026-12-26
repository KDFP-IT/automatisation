<script setup>
import { computed, onUnmounted, ref } from 'vue'

import AddressAdvice from './AddressAdvice.vue'

const manualLegal = ref(false)
const manualConfirmed = ref(false)
const needsCheck = item => item.group.confirm || item.legal
function update(item, value, legal = false) {
  item.value = value
  item.confirmed = false
  item.legal = legal || item.legal
}
const mode = ref('batch')
const file = ref(null)
const addresses = ref([])
const checking = ref(false)
const hints = computed(() => addresses.value.filter(item => (needsCheck(item) && !item.confirmed) || (item.group.hint && !item.value.trim())).length)
const role = ref('Заместитель Главы города, начальник управления городского развития')
const signatory = ref('Н.Ю. Хаблюк')
const origin = ref('')
const destination = ref('')
const busy = ref(false)
const error = ref('')
const batch = ref(null)
const route = ref(null)
const elapsed = ref(0)
let timer
let poller
let startedAt
let jobId
let disposed = false

const ready = computed(() => mode.value === 'batch'
  ? file.value && !checking.value && addresses.value.length && addresses.value.every(item => (item.group.address || item.value.trim()) && (!needsCheck(item) || item.confirmed)) && role.value.trim() && signatory.value.trim()
  : origin.value.trim() && destination.value.trim() && (!manualLegal.value || manualConfirmed.value))
const progress = computed(() => batch.value?.total ? Math.round(batch.value.done / batch.value.total * 100) : 0)
const duration = computed(() => `${Math.floor(elapsed.value / 60)} мин ${elapsed.value % 60} с`)
const stage = computed(() => mode.value === 'manual' ? 'Построение маршрута'
  : !batch.value ? 'Чтение Excel' : batch.value.stage || 'Подготовка маршрутов')
const maps = computed(() => route.value?.combined_legs?.map(leg => ({
  title: leg.mode, address: `${leg.from} → ${leg.to}`, km: `${leg.km} км`, url: `/transport/files/${encodeURIComponent(leg.image.split(/[\\/]/).pop())}`
})) ?? [])

function selectMode(value) {
  if (busy.value) return
  mode.value = value
  error.value = ''
}

async function selectFile(selected) {
  if (busy.value || !selected) return
  error.value = ''
  file.value = null
  addresses.value = []
  checking.value = false
  if (!selected.name.toLowerCase().endsWith('.xlsx') || selected.size > 5 * 1024 * 1024) {
    error.value = 'Выберите файл Excel (.xlsx) размером до 5 МБ.'
    return
  }
  file.value = selected
  batch.value = null
  checking.value = true
  const body = new FormData()
  body.append('workbook', selected)
  try {
    const data = await json(await fetch('/transport/check-addresses', { method: 'POST', body }), 'Проверка адресов')
    if (file.value === selected) addresses.value = data.groups.map((group, index) => ({ index, group, value: '', confirmed: false, legal: false }))
  } catch (problem) {
    if (file.value === selected) error.value = problem.message
  } finally {
    if (file.value === selected) checking.value = false
  }
}

async function json(response, stage = 'Сервис маршрутов') {
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    if (response.status >= 500) throw new Error(`${stage} — портал вернул HTTP ${response.status}. Повторите позже. Если ошибка повторится, сообщите время и этап.`)
    throw new Error(typeof data?.detail === 'string' ? data.detail : 'Сервис маршрутов временно недоступен. Повторите попытку.')
  }
  return data
}

function finish() {
  busy.value = false
  clearInterval(timer)
  clearTimeout(poller)
}

async function poll() {
  if (disposed) return
  try {
    const response = await fetch(`/transport/batch/${jobId}`, { headers: { Accept: 'application/json' }, cache: 'no-store' })
    if (response.status === 401 || response.status === 403 || response.status === 404) {
      finish()
      throw new Error('Расчёт недоступен. Войдите в портал и запустите его заново.')
    }
    batch.value = await json(response, 'Получение статуса расчёта')
    error.value = ''
    if (batch.value.finished) {
      finish()
      return
    }
  } catch (problem) {
    if (disposed) return
    error.value = problem.message
    // Continue polling after temporary transport/network errors.
    if (!busy.value) return
  }
  if (!disposed) poller = setTimeout(poll, 2000)
}

async function start(retry = false) {
  if (!ready.value || busy.value) return
  busy.value = true
  error.value = ''
  elapsed.value = 0
  startedAt = Date.now()
  timer = setInterval(() => { elapsed.value = Math.floor((Date.now() - startedAt) / 1000) }, 1000)
  try {
    await json(await fetch('/transport/health', { cache: 'no-store' }), 'Проверка сервиса маршрутов')
    if (mode.value === 'batch') {
      const body = new FormData()
      body.append('workbook', file.value)
      if (retry) body.append('previous_id', jobId)
      body.append('edits', JSON.stringify(addresses.value.filter(item => item.value.trim() || item.confirmed).map(item => ({ ...item, value: item.value.trim() || item.group.address }))))
      body.append('role', role.value.trim())
      body.append('signatory', signatory.value.trim())
      const data = await json(await fetch('/transport/batch', { method: 'POST', body, headers: { Accept: 'application/json' } }))
      batch.value = null
      jobId = data.id
      await poll()
    } else {
      route.value = null
      route.value = await json(await fetch('/transport/api/route', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ address_from: origin.value.trim(), address_to: destination.value.trim() })
      }))
      finish()
    }
  } catch (problem) {
    error.value = problem.message
    finish()
  }
}

onUnmounted(() => { disposed = true; finish() })
</script>

<template>
  <section class="mx-auto w-full max-w-[1440px] px-4 py-6 sm:px-8 sm:py-10">
    <UButton to="/" icon="i-lucide-arrow-left" color="neutral" variant="ghost">Все инструменты</UButton>
    <h1 class="mt-5 text-[30px] font-bold leading-tight tracking-[-0.035em] text-highlighted sm:text-4xl">Транспортные схемы КАЦ</h1>
    <p class="mt-3 text-base text-muted">Построение маршрутов доставки материалов и подготовка схем для согласования.</p>

    <div class="mt-6 flex flex-wrap gap-2" role="group" aria-label="Режим расчёта">
      <UButton :color="mode === 'batch' ? 'primary' : 'neutral'" :variant="mode === 'batch' ? 'solid' : 'outline'" icon="i-lucide-file-spreadsheet" :disabled="busy" :aria-pressed="mode === 'batch'" @click="selectMode('batch')">Из Excel</UButton>
      <UButton :color="mode === 'manual' ? 'primary' : 'neutral'" :variant="mode === 'manual' ? 'solid' : 'outline'" icon="i-lucide-route" :disabled="busy" :aria-pressed="mode === 'manual'" @click="selectMode('manual')">По двум адресам</UButton>
    </div>

    <div class="mt-6 grid items-start gap-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <UCard>
        <template #header><h2 class="text-xl font-semibold text-highlighted">{{ mode === 'batch' ? 'Файл маршрутов' : 'Адреса маршрута' }}</h2></template>
        <form id="transport-form" class="space-y-5" @submit.prevent="start()">
          <template v-if="mode === 'batch'">
            <label @dragover.prevent @drop.prevent="selectFile($event.dataTransfer.files[0])" class="relative flex min-h-40 cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-accented p-5 text-center hover:border-primary focus-within:ring-2 focus-within:ring-primary" :class="busy ? 'opacity-60' : ''">
              <input type="file" accept=".xlsx" :disabled="busy" class="absolute inset-0 cursor-pointer opacity-0" aria-label="Выбрать Excel" @change="selectFile($event.target.files?.[0]); $event.target.value = ''">
              <UIcon :name="file ? 'i-lucide-file-spreadsheet' : 'i-lucide-upload'" class="size-7 text-primary" />
              <span class="max-w-full break-all font-semibold">{{ file?.name || 'Выбрать файл Excel' }}</span>
              <span class="text-sm text-muted">{{ file ? `${(file.size / 1024).toFixed(1)} КБ · нажмите для замены` : 'или перетащите XLSX сюда · до 5 МБ' }}</span>
            </label>
            <p v-if="checking" class="text-sm text-muted" role="status">Проверяем адреса в Excel…</p>
            <details v-if="addresses.length" :open="addresses.some(item => item.group.hint || item.group.confirm)" class="rounded-lg border border-default p-3 text-sm">
              <summary class="cursor-pointer font-semibold">Адреса из Excel · {{ addresses.length }} <span v-if="hints" class="text-warning">· проверьте {{ hints }}</span></summary>
              <p class="my-2 text-muted">Исправление действует для всех перечисленных строк только в этом расчёте. Оставьте поле пустым, чтобы взять адрес из Excel.</p>
              <div class="max-h-80 overflow-y-auto divide-y divide-default">
                <div v-for="item in addresses" :key="item.index" class="space-y-1 py-3 pr-2">
                  <p class="font-semibold">{{ item.group.field === 'address_from' ? 'Отправление' : 'Объект' }} · строки {{ item.group.rows.join(', ') }}</p>
                  <p class="break-words">{{ item.group.address }}</p>
                  <p v-if="item.group.reason" class="text-xs text-muted">{{ item.group.reason }}</p>
                  <p v-if="item.group.hint && !item.value.trim()" class="text-warning">{{ item.group.hint }}</p>
                  <UInput :model-value="item.value" @update:model-value="update(item, $event)" :aria-label="'Уточнить адрес для строк ' + item.group.rows.join(', ')" class="w-full" :disabled="busy" maxlength="400" placeholder="Уточнить адрес — город, улица, дом" />
                  <AddressAdvice :address="item.value || item.group.address" :warehouse="item.group.field === 'address_from'" :inn="item.group.inn" :kpp="item.group.kpp" :disabled="busy" @choose="(value, legal) => update(item, value, legal)" />
                  <div v-if="needsCheck(item)" class="rounded-lg border border-warning/40 p-3">
                    <p class="mb-2 text-warning">{{ item.legal ? 'Выбран юридический адрес.' : 'Склад не подтверждён в исходных данных.' }} Проверьте место отгрузки.</p>
                    <UCheckbox v-model="item.confirmed" :disabled="busy || !(item.value.trim() || item.group.address)" label="Подтверждаю место отгрузки для указанных строк" />
                  </div>
                </div>
              </div>
            </details>
            <div class="border-t border-default pt-4">
              <h3 class="mb-3 font-semibold text-highlighted">Реквизиты согласования</h3>
              <div class="space-y-3">
                <UFormField label="Должность согласующего" required><UInput v-model="role" class="w-full" :disabled="busy" maxlength="200" /></UFormField>
                <UFormField label="ФИО согласующего" required><UInput v-model="signatory" class="w-full" :disabled="busy" maxlength="120" /></UFormField>
              </div>
            </div>
          </template>
          <template v-else>
            <UFormField label="Адрес склада поставщика" required><UInput v-model="origin" @update:model-value="manualConfirmed = false" class="w-full" :disabled="busy" placeholder="Город, улица, дом" /></UFormField>
            <AddressAdvice :address="origin" warehouse :disabled="busy" @choose="(value, legal) => { origin = value; manualLegal = manualLegal || legal; manualConfirmed = false }" />
            <UCheckbox v-if="manualLegal" v-model="manualConfirmed" :disabled="busy" label="Отгрузка действительно производится по указанному адресу" />
            <UFormField label="Адрес объекта строительства" required><UInput v-model="destination" class="w-full" :disabled="busy" placeholder="Город, улица, дом" /></UFormField>
            <AddressAdvice :address="destination" :disabled="busy" @choose="destination = $event" />
          </template>
        </form>
        <template #footer>
          <div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div class="min-w-0 flex-1" role="status">
              <div v-if="busy" class="rounded-lg bg-muted px-3 py-2">
                <div class="flex items-center gap-2 text-sm"><UIcon name="i-lucide-loader-circle" class="size-4 shrink-0 text-primary motion-safe:animate-spin"/><span class="font-medium">{{ stage }}</span><span class="ml-auto shrink-0 tabular-nums text-muted">{{ duration }}</span></div>
                <p v-if="batch && mode === 'batch'" class="mt-1 text-xs text-muted">{{ batch.done }} из {{ batch.total }} маршрутов</p>
                <div class="mt-2 h-1.5 overflow-hidden rounded-full bg-accented"><div class="h-full rounded-full bg-primary transition-all" :class="!batch || mode === 'manual' || progress === 100 ? 'transport-progress' : ''" :style="{ width: !batch || mode === 'manual' || progress === 100 ? '33%' : `${progress}%` }" /></div>
              </div>
            </div>
            <UButton type="submit" form="transport-form" size="lg" :disabled="!ready || busy" class="shrink-0 self-end justify-center sm:self-auto">{{ mode === 'batch' ? 'Рассчитать маршруты' : 'Построить маршрут' }}</UButton>
          </div>
        </template>
      </UCard>
      <UCard>
        <template #header><h2 class="text-xl font-semibold text-highlighted">{{ mode === 'batch' ? 'Требования к Excel' : 'Правила расчёта' }}</h2></template>
        <div v-if="mode === 'batch'" class="space-y-3 text-sm">
          <p>Лист <strong>«Маршруты»</strong>, от 1 до 30 маршрутов. Подойдёт файл из считывания КП или ваш XLSX. В первой строке укажите названия столбцов в любом порядке. Каждая следующая строка — одна пара адресов.</p>
          <div class="overflow-hidden rounded-lg border border-default"><table class="w-full text-left"><thead class="bg-muted"><tr><th class="p-3">Столбец</th><th class="p-3">Заполнение</th></tr></thead><tbody class="divide-y divide-default"><tr v-for="(column, i) in ['Адрес отправления', 'Адрес объекта', 'Поставщик', 'Материал', 'Примечание', 'ИНН', 'КПП']" :key="column"><td class="p-3">{{ column }}</td><td class="p-3 text-muted">{{ i < 2 ? 'Обязательно' : 'По возможности' }}</td></tr></tbody></table></div>
        </div>
        <div class="mt-4 space-y-2 text-sm">
          <h3 class="font-semibold">Как указать адрес для карты</h3>
          <p>По ИНН и КПП можно найти адрес организации. Прежде чем использовать его, сверьте с местом отгрузки. Подсказки DaData применяются только по вашему выбору.</p>
          <p>Регион, населённый пункт, улица, дом и корпус. Для склада укажите место отгрузки, для объекта — точку подъезда.</p>
          <p class="rounded-lg bg-muted p-3">Кемеровская область, г. Кемерово, ул. Автозаводская, 6</p>
          <p>Если у въезда нет адреса, укажите координаты в порядке «широта, долгота» с точкой в дробной части, например 55.3542, 86.0858.</p>
          <p class="text-muted">Одного названия стройки или города недостаточно для точного расстояния. Название проекта, офис, телефон и условия доставки оставьте в примечании к Excel.</p>
        </div>
        <h3 v-if="mode === 'batch'" class="mt-5 font-semibold">Как выбирается маршрут</h3>
        <div class="mt-2 divide-y divide-default text-sm">
          <div v-for="rule in [['До 200 км', 'Автомобильный'], ['Свыше 200 до 500 км', 'Авто и авто–ЖД–авто'], ['Свыше 500 км', 'Авто–ЖД–авто']]" :key="rule[0]" class="flex items-center justify-between gap-3 py-3"><span class="text-muted">{{ rule[0] }}</span><span class="text-right font-medium">{{ rule[1] }}</span></div>
        </div>
      </UCard>
    </div>

    <UAlert v-if="error" class="mt-6" color="error" :description="error" />
    <UCard v-if="mode === 'batch' && batch" class="mt-6">
      <template #header><div class="flex flex-wrap items-center justify-between gap-3"><div><h2 class="text-xl font-semibold">{{ batch.finished ? 'Результат расчёта' : 'Ход расчёта' }}</h2><p class="mt-1 text-sm text-muted">{{ batch.name }} · {{ batch.done }} из {{ batch.total }} строк</p></div><UButton v-if="batch.download" :to="batch.download" external download icon="i-lucide-download" size="lg">Скачать Word</UButton></div></template>
      <UAlert v-if="batch.error" color="error" :description="batch.error" />
      <UAlert v-else-if="batch.finished" :color="batch.warnings.length ? 'warning' : 'success'" :description="batch.warnings.length ? 'Документ сформирован с замечаниями.' : 'Транспортные схемы сформированы. Word готов к скачиванию.'" />
      <div v-if="batch.finished && batch.failed?.length" class="mt-4 space-y-2">
        <p class="text-sm">Не рассчитаны строки {{ batch.failed.join(', ') }}. Уточните адреса выше. В течение часа можно сохранить готовые схемы и пересчитать только ошибки и изменённые строки.</p>
        <UButton icon="i-lucide-refresh-cw" variant="outline" :disabled="busy || !ready" @click="start(true)">Повторить для ошибок и изменений</UButton>
      </div>
      <div v-if="batch.warnings.length" class="mt-4"><h3 class="font-semibold">Замечания</h3><ul class="mt-2 list-disc space-y-1 pl-5 text-sm text-muted"><li v-for="warning in batch.warnings" :key="warning">{{ warning }}</li></ul></div>
    </UCard>
    <UCard v-if="mode === 'manual' && route" class="mt-6">
      <template #header><h2 class="text-xl font-semibold">Результат маршрута</h2></template>
      <UAlert v-if="route.mode === 'error'" color="error" :description="route.rail_error || 'Маршрут не рассчитан.'" />
      <template v-else>
        <p class="font-semibold">{{ route.recommended_transport }}</p><p class="mt-2 text-sm text-muted">{{ route.comparison_summary }}</p>
        <UAlert v-if="route.station_note" class="mt-3" color="warning" :description="route.station_note" />
        <div class="mt-5 space-y-6">
          <section v-if="route.image_file" class="space-y-3">
            <h3 class="text-lg font-semibold">{{ route.mode === 'rail_priority' ? 'Прямой автомобильный маршрут (для сравнения)' : 'Прямой автомобильный маршрут' }}</h3>
            <div class="overflow-hidden rounded-lg border border-default"><div class="p-4"><h3 class="font-semibold">Автомобильный маршрут</h3><p class="text-sm text-muted">{{ route.distance }} · {{ route.duration }}</p></div><img :src="route.download_url" alt="Карта автомобильного маршрута" class="w-full" loading="lazy"><div class="flex flex-wrap gap-2 p-3"><UButton :to="route.download_url" external download color="neutral" variant="outline" icon="i-lucide-download">Скачать карту</UButton><UButton v-if="route.yandex_url" :to="route.yandex_url" target="_blank" rel="noopener noreferrer" color="neutral" variant="ghost">Яндекс Карты</UButton></div></div>
          </section>
          <section v-if="maps.length" class="space-y-4">
            <h3 class="text-lg font-semibold">Комбинированный маршрут (авто–ЖД–авто)</h3>
            <div v-for="(map, index) in maps" :key="index" class="overflow-hidden rounded-lg border border-default"><div class="p-4"><h3 class="font-semibold">Участок {{ index + 1 }} · {{ map.title }} · {{ map.km }}</h3><p class="text-sm text-muted">{{ map.address }}</p></div><img :src="map.url" alt="Карта участка" class="w-full" loading="lazy"><div class="p-3"><UButton :to="map.url" external download color="neutral" variant="outline" icon="i-lucide-download">Скачать карту</UButton></div></div>
          </section>
        </div>
      </template>
    </UCard>
  </section>
</template>

<style scoped>
.transport-progress { animation: transport-progress 2s ease-in-out infinite alternate; }
@keyframes transport-progress { from { transform: translateX(0); } to { transform: translateX(200%); } }
@media (prefers-reduced-motion: reduce) { .transport-progress { animation: none; } }
</style>
