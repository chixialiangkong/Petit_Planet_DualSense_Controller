// Exercise actual virtual touch hardware on the local test AVD. Requires -grpc-use-token.
import {readFileSync} from 'node:fs'
import {connect} from 'node:http2'
import {execFileSync} from 'node:child_process'
import {setTimeout as delay} from 'node:timers/promises'
import assert from 'node:assert/strict'

const serial = process.env.ANDROID_SERIAL
assert.match(serial, /^emulator-\d+$/)
const adb = (...args) => execFileSync('adb', ['-s',serial,...args],{encoding:'utf8'})
const ini = Object.fromEntries(readFileSync(process.argv[2], 'utf8').split(/\r?\n/).map(line=>{
  const i = line.indexOf('=')
  return [line.slice(0,i).trim(),line.slice(i+1).trim()]
}))
assert.equal('emulator-'+ini['port.serial'],serial)
assert.ok(ini['grpc.token'] && /^\d+$/.test(ini['grpc.port']))
const windows = adb('shell','dumpsys window windows')
assert.match(windows,/io\.petitpad\.receiver\.(Touch|Key)TestActivity/)
const keys = new Map()
for(const part of windows.split(/Window #\d+ Window\{/)){
  const label = part.match(/^\w+ u0 PetitPad-([^}]+)}/)?.[1]
  const frame = part.match(/ frame=\[(\d+),(\d+)\]\[(\d+),(\d+)\]/)
  if(!label || !frame) continue
  const [,l,t,r,b] = frame.map(Number)
  keys.set(keys.has(label) ? label+"2" : label,[(l+r)>>1,(t+b)>>1])
}
const fingers = process.argv.slice(3).map(label=> {
  assert.ok(keys.has(label), 'Missing button '+label)
  const [x,y] = keys.get(label)
  return label === "摇杆" ? [x+46,y-35] : [x,y]
})
assert.ok(fingers.length && fingers.length <= 5)
const client = connect('http://127.0.0.1:'+ini['grpc.port'])
function int(n) { return n < 128 ? [n] : [128|(n&127), ...int(n>>>7)] }
function send(id,down){
  const [x,y] = fingers[id]
  // emulator_controller.proto TouchEvent.touches, x/y/identifier/pressure
  const contact = [8,...int(x),16,...int(y),24,id+1,32,...int(down ? 850 : 0)]
  const data = Buffer.from([10,contact.length,...contact])
  const header = Buffer.alloc(5)
  header.writeUInt32BE(data.length,1)
  return new Promise((resolve,reject)=>{
    const stream = client.request({
      ':method':'POST',':path':'/android.emulation.control.EmulatorController/sendTouch',
      'content-type':'application/grpc',te:'trailers','authorization':'Bearer '+ini['grpc.token']
    })
    let status
    function onHeaders(h) { status = h['grpc-status'] ?? status }
    stream.on('response',onHeaders).on('trailers',onHeaders).on('error',reject)
    stream.on('end',()=>status==='0' ? resolve() : reject(Error('sendTouch status '+status)))
    stream.resume()
    stream.end(Buffer.concat([header,data]))
  })
}
const active = []
try {
  for (let i=0;i<fingers.length;i++){
    active.push(i)
    await send(i,true)
    await delay(180)
  }
  await delay(450)
} finally {
  while (active.length){
    await send(active.pop(),false).catch(e=>console.error(e.message))
    await delay(120)
  }
  client.close()
}
