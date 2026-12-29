import {readFile} from 'node:fs/promises'
import {createHash} from 'node:crypto'
export const dynamic='force-dynamic'
export async function GET(){
  const headers={'Cache-Control':'private, no-store'}
  const file=process.env.TF_QE_SCAN
  if(!file)return Response.json({empty:true},{headers})
  try{
    const bytes=await readFile(file)
    if(createHash('sha256').update(bytes).digest('hex')!==process.env.TF_QE_SHA256)throw Error()
    const data=JSON.parse(bytes.toString())
    if(data.product!=='QE'||data.research_only!==true||data.paper!==false||
       data.certified!==false||!Array.isArray(data.trace)||!data.trace.length)throw Error()
    return Response.json(data,{headers})
  }catch{return Response.json({},{status:422,headers})}
}
