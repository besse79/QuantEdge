export async function POST(request){
 try{
  const response=await fetch((process.env.QUANTEDGE_API_URL||"http://127.0.0.1:8000")+"/portfolio-backtest",{
   method:"POST",headers:{"Content-Type":"application/json"},body:await request.text(),
   cache:"no-store",signal:AbortSignal.timeout(30000)
  });
  return new Response(await response.text(),{status:response.status,headers:{"Content-Type":"application/json"}});
 }catch{
  return Response.json({status:"NO_GO",detail:"API QuantEdge indisponible",signals_generated:false,trades:null,metrics:null},{status:503});
 }
}
