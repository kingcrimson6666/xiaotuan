import test from 'node:test'
import assert from 'node:assert/strict'
import { splitBatch } from './batch.mjs'

function frame(value) {
  const head=Buffer.alloc(4)
  head.writeUInt32BE(Buffer.byteLength(value))
  return Buffer.concat([head,Buffer.from(value)])
}
test('preserves UTF-8 and exact JSON representation',()=>{
  const items=['{"n":9007199254740997,"text":"云端🎧"}','{ "n":42, "text":"\\u695a" }']
  assert.deepEqual(splitBatch(Buffer.concat(items.map(frame))).map(b=>b.toString()),items)
})
test('rejects a malformed or oversized batch before delivery',()=>{
  for (const value of [Buffer.alloc(0),Buffer.alloc(32769),frame('a'),
     Buffer.concat([frame('a'),frame('')]),Buffer.concat(Array(33).fill(frame('a'))),
     Buffer.concat([frame('a'),frame('a'),Buffer.alloc(2)]),
     Buffer.concat([frame('a'),frame('a').subarray(0,4)])]) {
    assert.throws(()=>splitBatch(value))
  }
})
