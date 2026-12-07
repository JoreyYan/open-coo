/** Image receipts must prove the requested originals are visible in the requested document section. */
export function docImageReceipt(value,args) {
  if (value?.verified!==true || value.url!==args.url || value.section!==(args.section??'').trim()
    || !Array.isArray(value.images) || value.images.length!==args.images.length) return null
  const complete=value.images.every((image,index)=>image.verified===true
    && image.source_url===args.images[index].url && image.block_id && image.file_token
    && /^[a-f0-9]{64}$/.test(image.sha256??''))
  return complete?value:null
}

/** Read the same images without repeating any document mutation. */
export function docImageReadArgs(args) {
  return {url:args.url,images:args.images,...(args.section?{section:args.section}:{})}
}
