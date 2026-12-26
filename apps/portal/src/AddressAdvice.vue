<script setup>
import { ref, watch } from 'vue'
const props = defineProps({ address: String, warehouse: Boolean, inn: String, kpp: String, disabled: Boolean })
const emit = defineEmits(['choose'])
const inn = ref(props.inn || '')
const kpp = ref(props.kpp || '')
const pending = ref(false)
const response = ref(null)
let version = 0
watch([() => props.address, inn, kpp], () => { version++; response.value = null })
async function lookup(party) {
  const request = ++version
  pending.value = true
  response.value = null
  try {
    const res = await fetch('/transport/address-advice', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(party ? { inn: inn.value.trim(), kpp: kpp.value.trim() } : { address: props.address.trim() })
    })
    const data = await res.json()
    if (request === version) response.value = res.ok ? data : { message: typeof data.detail === 'string' ? data.detail : 'Проверьте реквизиты.' }
  } catch {
    if (request === version) response.value = { message: 'Не удалось получить подсказку. Введите адрес вручную.' }
  } finally { pending.value = false }
}
</script>

<template>
  <div class="space-y-2 text-sm">
    <div class="flex flex-wrap items-center gap-2">
      <UButton v-if="address?.trim()" variant="link" size="sm" class="px-0" icon="i-lucide-map-pin" :disabled="disabled || pending" @click="lookup(false)">Проверить адрес в DaData</UButton>
      <UIcon v-if="pending" class="animate-spin" name="i-lucide-loader-circle"/>
    </div>
    <details v-if="warehouse">
      <summary class="cursor-pointer text-muted">Найти адрес организации по ИНН</summary>
      <div class="mt-2 flex flex-wrap gap-2">
        <UInput v-model="inn" class="w-36" placeholder="ИНН" maxlength="12" :disabled="disabled" />
        <UInput v-model="kpp" class="w-36" placeholder="КПП, если есть" maxlength="9" :disabled="disabled" />
        <UButton variant="outline" :disabled="disabled || pending || !inn.trim()" @click="lookup(true)">Найти</UButton>
      </div>
    </details>
    <div v-if="response" class="space-y-1 rounded-lg bg-muted p-3">
      <p :class="response.legal ? 'text-warning' : 'text-muted'">{{ response.message }}</p>
      <button v-for="addressValue in response.values" :key="addressValue" type="button" class="block cursor-pointer text-left text-primary hover:underline" :disabled="disabled" @click="emit('choose', addressValue, response.legal); response = null">{{ addressValue }}</button>
    </div>
  </div>
</template>
