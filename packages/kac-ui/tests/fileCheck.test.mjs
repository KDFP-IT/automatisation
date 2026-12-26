import test from 'node:test'
import assert from 'node:assert/strict'
import { checkInput } from '../src/composables/fileCheck.js'

test('shows local errors for empty, renamed and unavailable files', async () => {
  assert.match(await checkInput(new File([], 'empty.pdf')), /пустой/)
  assert.match(await checkInput(new File(['not PDF'], 'bad.pdf'), 'Раздел 2/bad.pdf'), /Раздел 2/)
  assert.match(await checkInput(new File(['pdf'], 'bad.xlsx')), /XLSX/)
  assert.match(await checkInput({ name: 'file.docx', size: 100, slice() { throw new Error() } }), /недоступен/)
})

test('accepts Office archives and PDF header before upload', async () => {
  assert.equal(await checkInput(new File(['%PDF-1.7'], 'sample.pdf')), '')
  assert.equal(await checkInput(new File(['PK\x03\x04'], 'sample.docx')), '')
})
