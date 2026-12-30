import { handle } from "./handler.ts";
import { parseMesWorkbook } from "./workbook.ts";
const enc=new TextEncoder(), MIME="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const crcTable=new Uint32Array(256);
for(let i=0;i<256;i++){let c=i;for(let j=0;j<8;j++)c=(c&1)?0xedb88320^(c>>>1):c>>>1;crcTable[i]=c;}
function crc32(b:Uint8Array){let c=0xffffffff;for(const v of b)c=crcTable[(c^v)&255]^(c>>>8);return (c^0xffffffff)>>>0;}
function bytes(n:number){const a=new Uint8Array(n);return {a,d:new DataView(a.buffer)};}
function concat(parts:Uint8Array[]){const out=new Uint8Array(parts.reduce((n,p)=>n+p.length,0));let i=0;for(const p of parts){out.set(p,i);i+=p.length;}return out;}
function zip(files:Record<string,string>){
 const local:Uint8Array[]=[], central:Uint8Array[]=[];let offset=0;
 for(const [name,xml] of Object.entries(files)){
  const n=enc.encode(name),data=enc.encode(xml),crc=crc32(data);
  const h=bytes(30);h.d.setUint32(0,0x04034b50,true);h.d.setUint16(4,20,true);h.d.setUint32(14,crc,true);
  h.d.setUint32(18,data.length,true);h.d.setUint32(22,data.length,true);h.d.setUint16(26,n.length,true);
  const c=bytes(46);c.d.setUint32(0,0x02014b50,true);c.d.setUint16(4,20,true);c.d.setUint16(6,20,true);
  c.d.setUint32(16,crc,true);c.d.setUint32(20,data.length,true);c.d.setUint32(24,data.length,true);
  c.d.setUint16(28,n.length,true);c.d.setUint32(42,offset,true);
  local.push(h.a,n,data);central.push(c.a,n);offset+=30+n.length+data.length;
 }
 const e=bytes(22),n=Object.keys(files).length;
 e.d.setUint32(0,0x06054b50,true);e.d.setUint16(8,n,true);e.d.setUint16(10,n,true);
 e.d.setUint32(12,central.reduce((v,p)=>v+p.length,0),true);e.d.setUint32(16,offset,true);
 return concat([...local,...central,e.a]);
}
function row(i:number, cells:string[]){
 return `<row r="${i}">`+cells.map((v,j)=>`<c r="${String.fromCharCode(65+j)}${i}" t="str"><v>${v}</v></c>`).join("")+"</row>";
}
function fixture(){
 return {
 "[Content_Types].xml":'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="bin" ContentType="application/vnd.ms-excel.sheet.binary.macroEnabled.main"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/></Types>',
 "_rels/.rels":'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>',
 "xl/workbook.xml":'<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="NotasFiscais-Exportacao" sheetId="1" r:id="rId1"/></sheets></workbook>',
 "xl/_rels/workbook.xml.rels":'<Relationships><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
 "xl/metadata.xml":'<metadata/>',
 "docProps/core.xml":'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"/>',
 "xl/worksheets/sheet1.xml":'<worksheet><sheetData>'+
 row(1,["Data","Recebedor","Nota fiscal","Razão social","CNPJ","Status"])+
 row(2,["29/12/2026 11:21","M","000001","F","12.345.678/0001-90","Pré-nota lançada"])+
 row(3,["29/12/2026 10:00","M","000002","F","","Nota lançada"])+
 row(4,["29/12/2026 10:01","M","000003","F","98.765.432/0001-99","Nota cancelada"])+
 '</sheetData></worksheet>',
 };
}
function eq(a:unknown,b:unknown){if(a!==b)throw Error(`Expected ${b}, got ${a}`);}
const req=(body:Uint8Array|string,type=MIME,method="POST")=>new Request("https://example.invalid",{
 method,headers:{"content-type":type},...(method==="POST"?{body:typeof body==="string"?body:body.slice()}:{})
});
Deno.test("original MES stored ZIP with empty core metadata is parsed server-side",async()=>{
 const raw=zip(fixture()),p=await parseMesWorkbook(raw);
 eq(p.p_total_origem,3);eq(p.p_registros[0].numero_nf,"1");eq(p.p_registros[0].data_recebimento,"2026-12-29");
 eq(p.p_registros[1].cnpj,null);eq(p.p_registros[2].status,"Nota cancelada");
 eq(p.p_sha256.length,64);eq("p_extraido_em" in p,false);
 let calls=0;
 const env={url:"https://example.invalid",serviceKey:"fake",insert:async(payload:Record<string,unknown>)=>{calls++;
  eq(payload.p_sha256,p.p_sha256);eq(payload.p_total_origem,3);eq("p_cobertura_integral" in payload,false);
  return {status:"RECEBIDA",overlay_id:1,somente_supressao:true,continuity_ok:true,total_origem:1,
   recebido_em:"2026-12-30T15:00:00Z",cnpj:"MUST_NOT_LEAK"};}};
 eq((await handle(req('{"p_cobertura_integral":true}',"application/json"),env)).status,415);
 eq((await handle(req(raw,MIME,"GET"),env)).status,405);eq(calls,0);
 const r=await handle(req(raw),env);eq(r.status,200);eq(calls,1);eq((await r.text()).includes("MUST_NOT_LEAK"),false);
});
Deno.test("malformed paths, ZIP/CRC, formulas, unknown statuses, extra sheet, DTD rejected before RPC",async()=>{
 const f=fixture(),variants:Uint8Array[]=[
  new Uint8Array([1,2,3]),
  zip({...f,"../escapa.xml":"<x/>"}),
  zip({...f,"xl/vbaProject.bin":"unauthorized"}),
  zip({...f,"[Content_Types].xml":f["[Content_Types].xml"].replace('spreadsheetml.sheet.main+xml','spreadsheetml.template.main+xml')}),
  zip({...f,"[Content_Types].xml":f["[Content_Types].xml"].replace('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml','application/vnd.ms-excel.sheet.macroEnabled.main+xml')}),
  zip({...f,"[Content_Types].xml":f["[Content_Types].xml"].replace('<Default Extension="bin"','<Override PartName="/xl/workbook.xml"')}),
  zip({...f,"[Content_Types].xml":f["[Content_Types].xml"].replace(/<Override PartName="\/xl\/workbook.xml"[^>]+\/>/,'')}),
  zip({...f,"xl/worksheets/sheet1.xml":f["xl/worksheets/sheet1.xml"].replace("<v>000002</v>","<f>1+1</f><v>2</v>")}),
  zip({...f,"xl/worksheets/sheet1.xml":f["xl/worksheets/sheet1.xml"].replace("Nota cancelada","Alien")}),
  zip({...f,"xl/workbook.xml":f["xl/workbook.xml"].replace("</sheets>",'<sheet name="Extra" sheetId="2" r:id="rId2"/></sheets>')}),
  zip({...f,"docProps/core.xml":'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'}),
  zip({...f,"xl/worksheets/sheet1.xml":f["xl/worksheets/sheet1.xml"].replace('row r="3"','row r="3" hidden="1"')}),
 ];
 const corrupted=zip(f);corrupted[50]^=1;variants.push(corrupted);
 let calls=0;const env={url:"https://example.invalid",serviceKey:"fake",insert:async()=>{calls++;return {};}};
 for(const v of variants)eq((await handle(req(v),env)).status,400);eq(calls,0);
});
Deno.test("aggregate continuity error never leaks identities",async()=>{
 const env={url:"https://example.invalid",serviceKey:"fake",insert:async()=>({
 status:"COBERTURA_NAO_COMPROVADA",reasons:["CONTINUIDADE_HISTORICA_NAO_COMPROVADA","SENSITIVE"],continuity_missing:2})};
 const r=await handle(req(zip(fixture())),env);eq(r.status,200);
 const s=await r.text();eq(s.includes("SENSITIVE"),false);eq(s.includes("CONTINUIDADE_HISTORICA_NAO_COMPROVADA"),true);
});
