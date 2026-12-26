import { test } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp,writeFile,readFile,rm,readdir } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { randomBytes,createHash } from 'node:crypto'
import { consumeTransfer, createTransfers } from './native-transfer.mjs'
import { operation } from './native-owner.mjs'

const stub=async(t)=>{
  const dir=await mkdtemp(join(tmpdir(),'xt-file-test-'))
  t.after(()=>rm(dir,{force:true,recursive:true}))
  const origin=join(dir,'演示.pdf')
  const output=join(dir,'saved.pdf')
  const bytes=randomBytes(65536*2+5)
  await writeFile(origin,bytes)
  const state={yes:true,online:true,asks:0,imports:[],stats:0,reads:0,folder:dir,dest:output,source:origin}
  const dialog={
    async showOpenDialog(){return {filePaths:[state.source]}},
    async showSaveDialog(){return {filePath:state.dest}}
  }
  async function owner(op){
    assert.equal(op.kind,'http')
    if(!op.confirm){
      state.stats++
      assert.equal(op.request.verb,'GET')
      return {path:'/workspace/演示.pdf',size:bytes.length,stamp:'a'.repeat(64)}
    }
    assert.equal(consumeTransfer(op),true)
    assert.equal(consumeTransfer(op),false)
    assert.equal(op.request.path,'/api/fs/transfer')
    const {body:b}=op.request
    const end=Math.min(b.offset+65536,bytes.length)
    const result={path:b.path,offset:end,done:end===bytes.length}
    if(b.action==='import'){
      assert.equal(b.sha256,createHash('sha256').update(bytes).digest('hex'))
      state.imports.push(Buffer.from(b.data,'base64'))
    }else{
      state.reads++
      result.data=bytes.subarray(b.offset,end).toString('base64')
    }
    if(state.revoke)state.online=false
    if(state.wrong)result.offset++
    return result
  }
  return {transfer:createTransfers({dialog,parent:()=>({}),owner,active:()=>state.online,confirm:async text=>{
    state.asks++
    assert.ok(text.detail.includes('演示.pdf'))
    return state.yes
  },documents:dir}),state,origin,output,bytes}
}
test('a single pick and confirmation authorize one bounded transfer, no clobber',async t=>{
  const {transfer,state,output,bytes}=await stub(t)
  const result=await transfer('upload','/workspace')
  assert.equal(result.path,'/workspace/演示.pdf')
  assert.equal(state.asks,1)
  assert.equal(state.imports.length,3)
  assert.deepEqual(Buffer.concat(state.imports),bytes)
  assert.equal((await transfer('download',result.path)).saved,true)
  assert.equal(state.asks,2)
  assert.equal(state.reads,3)
  assert.deepEqual(await readFile(output),bytes)
  await writeFile(output,'keep')
  await assert.rejects(transfer('download',result.path),/同名/)
  assert.equal((await readFile(output)).toString(),'keep')
})
test('cancellation, stale data and logout leave no file, only local user selection can import',async t=>{
  const {transfer,state}=await stub(t)
  const path='/workspace/演示.pdf'
  state.yes=false
  assert.equal((await transfer('upload','/workspace')).canceled,true)
  assert.equal((await transfer('download',path)).canceled,true)
  assert.equal(state.imports.length+state.reads,0)
  state.yes=true
  state.wrong=true
  await assert.rejects(transfer('download',path))
  state.wrong=false
  state.revoke=true
  await assert.rejects(transfer('download',path))
  assert.deepEqual(await readdir(state.folder),['演示.pdf'])
  state.online=true
  for(const path of ['../x','/workspace/../x','/workspace/.git','/workspace/\u202eabc','/workspace/a:b']){
    await assert.rejects(transfer('upload',path))
  }
  state.dest=join(state.folder,'bad.exe')
  await assert.rejects(transfer('download',path))
  state.source=join(state.folder,'test.pem')
  await assert.rejects(transfer('upload','/workspace'))
  assert.throws(()=>operation({path:'/api/fs/transfer',method:'POST',body:{action:'import'}}))
  assert.equal(consumeTransfer({confirm:true,request:{path:'/api/fs/transfer'}}),false)
})
