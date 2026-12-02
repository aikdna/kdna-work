// Reader-side seam for protected (licensed) assets. The password unlock
// implementation is delivered by the KDNA open line as a byte-frozen pure-JS
// module (route B: kdna-envelope-aead.mjs, RFC-0018 kdna.envelope.aead/0.1.0)
// and is registered here unchanged; until it is registered the reader says so
// honestly and never attempts cryptography of its own.
const PROTECTION_CODE='PROTECTION_BINDING_UNIMPLEMENTED';
let implementation=null;

// The current admission layer refuses protected manifests with this reason code.
export const isProtectionRefusal=code=>code===PROTECTION_CODE;
export function registerUnlock(fn){
  if(typeof fn!=='function')throw new Error('reader.unlock-implementation-required');
  implementation=fn;
}
export function unlockAvailable(){return implementation!==null;}

// RFC-0018 closed diagnostic set (12 codes) → interface copy. The frozen
// implementation reports codes; the reader owns only the wording.
const AUTH_MESSAGES=Object.freeze({
  KDNA_ENVELOPE_PROFILE_UNSUPPORTED:'此作品使用了当前版本不支持的加密标准，请升级阅读器。',
  KDNA_ENVELOPE_VERSION_UNSUPPORTED:'此作品的加密标准暂不受支持，请升级阅读器。',
  KDNA_ENVELOPE_ALG_UNSUPPORTED:'此作品使用的加密方式暂不受支持，请升级阅读器。',
  KDNA_ENVELOPE_WRAP_UNSUPPORTED:'此作品的密钥保护方式暂不受支持，请升级阅读器。',
  KDNA_ENVELOPE_NO_SLOTS:'这个文件缺少可用的解锁信息。',
  KDNA_ENVELOPE_KDF_MISMATCH:'文件的加密结构异常。',
  KDNA_KDF_UNSUPPORTED:'这个文件使用了当前版本尚不支持的加密方式。',
  KDNA_KDF_PARAMS_INVALID:'文件的加密设置不完整或已损坏。',
  KDNA_ENVELOPE_FIELD_LENGTH:'文件已损坏（加密数据不完整）。',
  KDNA_ENVELOPE_SHAPE_INVALID:'文件的加密信息不完整或已损坏。',
  KDNA_KW_INTEGRITY:'密码不正确。',
  KDNA_GCM_AUTH_FAILED:'密码不正确，或文件已被改动。',
  READER_CONTAINER_INVALID:'这个文件缺少可用的解锁信息，或使用了暂不受支持的许可方式。',
  READER_PASSWORD_REQUIRED:'请输入密码。',
  READER_UNLOCK_UNAVAILABLE:'当前版本尚不能解锁受保护的作品（解密能力交付后启用）。',
  READER_UNLOCK_FAILED:'解锁未完成，具体原因尚不明确。',
});
export const unlockMessage=code=>AUTH_MESSAGES[code]||AUTH_MESSAGES.READER_UNLOCK_FAILED;

// Second phase (browser protected read): after a successful unlock the reader
// hands {containerBytes, plaintextEntryBytes, observation} to the read source's
// openUnlocked, whose admission semantics come from the Core browser entry.
// Admission failures reuse the RFC-0018 wording above; reader-owned codes get
// their own honest copy, and anything unknown stays explicitly unclear.
const PROTECTED_READ_MESSAGES=Object.freeze({
  READER_PROTECTED_READ_UNAVAILABLE:'当前版本尚不能在界面中阅读受保护资产（浏览器受保护准入交付后启用）。',
  READER_PROTECTED_MATERIAL_INVALID:'受保护内容未被接受：解锁材料不完整。请重新解锁后重试。',
  READER_PROTECTED_READ_FAILED:'受保护内容未能打开，具体原因尚不明确。',
});
export const protectedReadMessage=code=>AUTH_MESSAGES[code]||PROTECTED_READ_MESSAGES[code]||PROTECTED_READ_MESSAGES.READER_PROTECTED_READ_FAILED;

// Optional capability: list credential slots without a password so the renderer
// can offer explicit slot selection (W-1 R3). An implementation without an
// inspect method, or any inspection failure, yields null — the dialog then
// keeps the single primary-slot flow and unlocks still report honestly.
export async function inspectAsset({assetBytes}={}){
  if(!implementation||typeof implementation.inspect!=='function')return null;
  if(!(assetBytes instanceof Uint8Array)||!assetBytes.length)return null;
  try{return await implementation.inspect({envelopeBytes:assetBytes});}catch{return null;}
}

// Honest classification for a failed open: the read chains refuse a protected
// container under their own general codes (observed: READ_CORE_INVALID /
// PROTECTION_BINDING_UNIMPLEMENTED), never "a readable file". When the declared
// container itself passes the producer-declaration rules and lists credential
// slots, the file is protected-and-awaiting-unlock, not damaged — the renderer
// then opens the lock dialog instead of a format failure. Detection only; the
// frozen implementation still performs every cryptographic step.
export async function isProtectedContainer({assetBytes}={}){
  const inspection=await inspectAsset({assetBytes});
  return !!(inspection&&Array.isArray(inspection.slots)&&inspection.slots.length);
}

// Call the registered implementation with exactly the envelope bytes, the
// password and the reading context; the reader adds no keys, storage or network
// of its own. The frozen module reads { envelope, password, context, slotIndex }
// and answers { plaintext, observation } or throws EnvelopeError { code }.
export async function unlockAsset({assetBytes,password,context=null,slotIndex=0}={}){
  if(!implementation)return {status:'unavailable',code:'READER_UNLOCK_UNAVAILABLE'};
  if(!(assetBytes instanceof Uint8Array)||!assetBytes.length)return {status:'failed',code:'KDNA_ENVELOPE_SHAPE_INVALID'};
  if(typeof password!=='string'||!password.length)return {status:'failed',code:'READER_PASSWORD_REQUIRED'};
  try{
    const result=await implementation({envelopeBytes:assetBytes,password,context,slotIndex});
    const plaintext=result?.plaintext??result?.plaintextEntryBytes;
    if(!(plaintext instanceof Uint8Array))return {status:'failed',code:'READER_UNLOCK_FAILED'};
    return {status:'available',plaintextEntryBytes:plaintext,observation:result.observation??null};
  }catch(error){
    return {status:'failed',code:typeof error?.code==='string'?error.code:'READER_UNLOCK_FAILED'};
  }
}
