export const batchProtocol = 'pa-native-batch-v1'

// Preserve the original JSON bytes. The renderer must still observe the same
// complete JSON-RPC frames, with the same precision and in the original order.
export function splitBatch(data) {
  if (!Buffer.isBuffer(data) || data.length > 32768) throw Error('invalid batch')
  const parts = []
  for (let pos=0; pos<data.length;) {
    if (pos+4>data.length || parts.length===32) throw Error('invalid header')
    const size=data.readUInt32BE(pos)
    pos+=4
    if (!size || pos+size>data.length) throw Error('invalid length')
    parts.push(data.subarray(pos,pos+size))
    pos+=size
  }
  if (parts.length < 2) throw Error('invalid count')
  return parts
}
