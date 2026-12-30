import {readFileSync} from "node:fs";
import {stripTypeScriptTypes} from "node:module";
import vm from "node:vm";
import assert from "node:assert/strict";
const code=readFileSync("supabase/functions/nf-xml-library-api/index.ts","utf8").replace(/^import .*;$/gm,"");
let handler, traces=[];
const key="0".repeat(20)+"55"+"0".repeat(22);
const hash="a".repeat(64);
const client={rpc(name){
 traces.push(name);
 if(name==="nf_xml_monitor_touch")return Promise.resolve({data:"2026-12-30T13:00:00Z"});
 if(name==="nf_xml_monitor_status_get")return Promise.resolve({data:"2026-12-29T13:00:00Z"});
 throw Error("RPC not allowed");
},from(name){
 traces.push(name);
 return {select(){return this},in(){return this},limit(){return Promise.resolve({data:[{chave:key,sha256:hash}]})},insert(){return Promise.resolve({data:[]})}};
}};
const context={Deno:{env:{get:()=> "test"},serve:fn=>handler=fn},createClient:()=>client,
 XMLParser:class{},XMLValidator:{validate:()=>false},Response,Request,TextDecoder,TextEncoder,crypto,console,atob,btoa};
vm.runInNewContext(stripTypeScriptTypes(code),context);
const call=async(action,payload={})=>{
 const response=await handler(new Request("https://example.invalid",{method:"POST",body:JSON.stringify({action,payload})}));
 return {status:response.statusCode??response.status,body:await response.json()};
}
for(const action of ["list","download","users","grant","match","buscar_avulso","cte_avulso","check_existing","ingest","monitor_list","monitor_download"]){
 traces=[];const r=await call(action,{monitorUpload:true});
 assert.equal(r.status,401,action);assert.equal(traces.length,0,action);
}
traces=[];
let r=await call("monitor_check_existing",{items:[{chave:key,sha256:hash}]});
assert.equal(r.status,200);assert.equal(r.body.data.results[0].status,"DUPLICADO");assert.deepEqual(traces,["nf_xml_documentos","nf_xml_monitor_touch"]);
r=await call("monitor_check_existing",{items:[{chave:key,sha256:"b".repeat(64)}]});
assert.equal(r.body.data.results[0].status,"CONFLITO");
traces=[];r=await call("monitor_ingest",{filename:"a.pdf",raw_base64:"eA=="});
assert.equal(r.status,400);assert.equal(traces.length,0);
traces=[];r=await call("monitor_ingest",{filename:"a.xml",raw_base64:"eA=="});
assert.equal(r.status,400);assert.deepEqual(traces,["nf_xml_importacoes"]);
traces=[];r=await call("monitor_check_existing",{items:[]});assert.equal(r.status,400);assert.equal(traces.length,0);
traces=[];r=await call("monitor_status",{source_key:"relatorio_geral"});
assert.equal(r.status,200);assert.deepEqual(r.body.data,{last_checked_at:"2026-12-29T13:00:00Z"});assert.deepEqual(traces,["nf_xml_monitor_status_get"]);
console.log("MONITOR_XML_UPLOAD_ONLY_OK");
