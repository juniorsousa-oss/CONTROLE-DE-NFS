import { handle } from "./handler.ts";
const secret = "test-only-secret-01234567890123456789";
const row=(status:string)=>({numero_nf:"1",cnpj:"12345678000190",serie:null,data_recebimento:"2026-12-29",status});
const payload={p_extraido_em:"2026-12-30T15:00:00+00:00",p_sha256:"a".repeat(64),p_total_origem:2,p_registros:[row("Nota lançada"),row("Pré-nota lançada")]};
const make=(body:unknown, token?:string, method="POST")=>new Request("https://example.invalid",{
 method,headers:{"content-type":"application/json",...(token?{"x-monitor-mes-secret":token}:{})},
 ...(method==="POST"?{body:JSON.stringify(body)}:{})
});
function eq(actual:unknown,want:unknown){if(actual!==want)throw Error(`Expected ${want}, got ${actual}`);}
Deno.test("server-only authentication, one write action and no raw response", async()=>{
 let calls=0;
 const env={secret,url:"https://example.invalid",serviceKey:"fake",insert:async()=>{calls++;return {
  status:"RECEBIDA",overlay_id:2,somente_supressao:true,continuity_ok:true,total_origem:1,
  cnpj:"MUST_NOT_LEAK",private_data:"MUST_NOT_LEAK"
 };}};
 eq((await handle(make(payload),env)).status,403);
 eq((await handle(make(payload,"wrong-secret"),env)).status,403);
 eq((await handle(make(payload,secret,"GET"),env)).status,405);
 eq((await handle(make(payload,secret),{...env,secret:undefined})).status,503);
 eq((await handle(make({...payload,p_cobertura_integral:true},secret),env)).status,400);
 eq((await handle(make({...payload,p_total_origem:3},secret),env)).status,400);
 eq(calls,0);
 const result=await handle(make(payload,secret),env);
 eq(result.status,200);eq(calls,1);
 const json=await result.text();
 eq(json.includes("MUST_NOT_LEAK"),false);
});
Deno.test("rejects unrecognized fiscal status and returns only aggregate error",async()=>{
 let calls=0;
 const env={secret,url:"https://example.invalid",serviceKey:"fake",insert:async()=>{calls++;
 return {status:"COBERTURA_NAO_COMPROVADA",reasons:["CONTINUIDADE_HISTORICA_NAO_COMPROVADA","SECRET"],continuity_missing:1};
 }};
 eq((await handle(make({...payload,p_registros:[row("invented"),row("Pré-nota lançada")]},secret),env)).status,400);
 eq(calls,0);
 const r=await handle(make(payload,secret),env);
 eq(r.status,200);eq(calls,1);
 const json=await r.text();
 eq(json.includes("SECRET"),false);
 eq(json.includes("CONTINUIDADE_HISTORICA_NAO_COMPROVADA"),true);
});
