import assert from 'node:assert/strict'
import { test } from 'node:test'
import { folderFromUrl, folderUrl, fromDrop, fromInput, neighbour, nextSelection, parentOf } from '../src/lib/files.ts'
import { spark } from '../src/lib/spark.ts'

const items = ['/a', '/b', '/c', '/d'].map((path) => ({ path }))
const pick = (current, anchor, clicked, keys = {}) =>
  [...nextSelection(items, new Set(current), anchor, clicked,
    { toggle: false, range: false, ...keys })].sort()

test('a plain click selects only that item', () => {
  assert.deepEqual(pick(['/a', '/b'], '/a', '/c'), ['/c'])
})
test('ctrl adds and removes', () => {
  assert.deepEqual(pick(['/a'], '/a', '/c', { toggle: true }), ['/a', '/c'])
  assert.deepEqual(pick(['/a', '/c'], '/c', '/c', { toggle: true }), ['/a'])
})
test('shift selects the range in either direction', () => {
  assert.deepEqual(pick(['/b'], '/b', '/d', { range: true }), ['/b', '/c', '/d'])
  assert.deepEqual(pick(['/c'], '/c', '/a', { range: true }), ['/a', '/b', '/c'])
})
test('shift without a usable anchor acts as a plain click', () => {
  assert.deepEqual(pick([], null, '/b', { range: true }), ['/b'])
  assert.deepEqual(pick([], '/gone', '/b', { range: true }), ['/b'])
})
test('parentOf', () => {
  assert.equal(parentOf('/a/b'), '/a')
  assert.equal(parentOf('/a'), '/')
  assert.equal(parentOf('/'), '/')
})
test('neighbour skips what cannot be previewed and stops at the ends', () => {
  const ok = (i) => i.path !== '/b'
  assert.equal(neighbour(items, '/a', 1, ok).path, '/c')
  assert.equal(neighbour(items, '/d', 1, ok), null)
  assert.equal(neighbour(items, '/a', -1, ok), null)
})
test('a folder input keeps its folders', () => {
  const got = fromInput([{ webkitRelativePath: 'trip/day 1/a.jpg' }, { webkitRelativePath: '' }])
  assert.deepEqual(got.map((g) => g.relative), ['trip/day 1', ''])
})
test('a dropped folder is walked past the first batch', async () => {
  const leaf = (name) => ({ name, isFile: true, file: (ok) => ok({ name }) })
  const batches = [[leaf('1'), leaf('2')], [leaf('3')], []]
  const folder = { name: 'trip', isFile: false,
    createReader: () => ({ readEntries: (ok) => ok(batches.shift()) }) }
  const got = await fromDrop([folder, leaf('x')])
  assert.deepEqual(got.map((g) => `${g.relative}|${g.file.name}`),
    ['trip|1', 'trip|2', 'trip|3', '|x'])
})
test('folder names survive the trip through the address bar', () => {
  for (const path of ['', '/data', '/data/50% off', '/data/C# notes?', '/data/a+b & ü']) {
    assert.equal(folderFromUrl(folderUrl(path)), path)
  }
  assert.equal(folderUrl('/data/C#'), '/files/data/C%23')
  assert.equal(folderFromUrl('/files/data/100%'), '/data/100%')
})
test('spark draws newest on the right and leaves gaps out', () => {
  assert.equal(spark([], 100, 20), '')
  assert.equal(spark([0, 50, 100], 100, 20, 100), 'M0.0 20.0 L50.0 10.0 L100.0 0.0')
  assert.equal(spark([null, 50, 100], 100, 20, 100), 'M50.0 10.0 L100.0 0.0')
  assert.equal(spark([0, 0], 100, 20), 'M0.0 20.0 L100.0 20.0')
})
