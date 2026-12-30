// Strict parser for the original MES XLSX (one sheet, six columns, text cells).
// No generic spreadsheet evaluator, external references, formulas, or ZIP extraction to disk.
import { SaxesParser } from "npm:saxes@6.0.0";

const MAX_ZIP=16*1024*1024, MAX_XML=24*1024*1024, MAX_UNPACK=32*1024*1024, MAX_ROWS=10000;
const names=new Set(["[Content_Types].xml","_rels/.rels","docProps/app.xml","docProps/core.xml",
 "xl/workbook.xml","xl/_rels/workbook.xml.rels","xl/styles.xml","xl/theme/theme1.xml",
 "xl/metadata.xml","xl/worksheets/sheet1.xml"]);
const required=["[Content_Types].xml","_rels/.rels","xl/workbook.xml","xl/_rels/workbook.xml.rels","xl/worksheets/sheet1.xml"];
const decoder=new TextDecoder("utf-8",{fatal:true});
const bad=():never=>{throw Error("MES_XLSX_INVALIDO");};
const header=["data","recebedor","notafiscal","razaosocial","cnpj","status"];
const token=(s:string)=>s.normalize("NFKD").toLowerCase().replace(/[^a-z0-9]/g,"");
const statuses=new Map(["Nota lançada","Pré-nota lançada","Nota cancelada","Aguardando pré-nota","Aguardando suprimentos"].map(s=>[token(s),s]));
const crcTable=new Uint32Array(256);
for(let i=0;i<256;i++){let c=i;for(let j=0;j<8;j++)c=(c&1)?0xedb88320^(c>>>1):c>>>1;crcTable[i]=c;}
function crc32(b:Uint8Array){let c=0xffffffff;for(const v of b)c=crcTable[(c^v)&255]^(c>>>8);return (c^0xffffffff)>>>0;}
async function inflate(data:Uint8Array, limit:number):Promise<Uint8Array>{
 const stream = new Blob([data.slice()]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
 const reader=stream.getReader();const result=new Uint8Array(limit);let n=0;
 try{
  while(true){const {done,value}=await reader.read();if(done)break;
   if(n+value.length>limit)bad();result.set(value,n);n+=value.length;}
 } finally {await reader.cancel().catch(()=>{});}
 if(n!==limit)bad();return result;
}
async function unzip(raw:Uint8Array):Promise<Map<string,string>>{
 if(raw.length<22||raw.length>MAX_ZIP)bad();
 const d=new DataView(raw.buffer,raw.byteOffset,raw.byteLength);
 const u16=(p:number)=>d.getUint16(p,true),u32=(p:number)=>d.getUint32(p,true);
 // Original export uses a plain ZIP32, no comments, no multipart/ZIP64.
 const end=raw.length-22;if(u32(end)!==0x06054b50||u16(end+4)||u16(end+6)||u16(end+8)!==u16(end+10)||u16(end+20))bad();
 const n=u16(end+10),size=u32(end+12),offset=u32(end+16);
 if(n<required.length||n>names.size||offset+size!==end)bad();
 const entries=new Map<string,{start:number,comp:number,uncomp:number,method:number,crc:number,local:number}>();
 let p=offset,total=0;
 for(let k=0;k<n;k++){
  if(p+46>end||u32(p)!==0x02014b50)bad();
  const flags=u16(p+8),method=u16(p+10),crc=u32(p+16),comp=u32(p+20),uncomp=u32(p+24),
   nl=u16(p+28),xl=u16(p+30),cl=u16(p+32),disk=u16(p+34),local=u32(p+42);
  if((flags&~0x0800)!==0||disk||!(method===0||method===8)||!nl||p+46+nl+xl+cl>end||
      !comp||!uncomp||uncomp>MAX_XML||uncomp>comp*200||(method===0&&comp!==uncomp))bad();
  const name=decoder.decode(raw.subarray(p+46,p+46+nl));
  if(!names.has(name)||entries.has(name)||local+30>offset||u32(local)!==0x04034b50)bad();
  if(u16(local+6)!==flags||u16(local+8)!==method||u32(local+14)!==crc||
      u32(local+18)!==comp||u32(local+22)!==uncomp)bad();
  const ll=u16(local+26),le=u16(local+28),start=local+30+ll+le;
  if(start+comp>offset||decoder.decode(raw.subarray(local+30,local+30+ll))!==name)bad();
  total+=uncomp;if(total>MAX_UNPACK)bad();
  entries.set(name,{start,comp,uncomp,method,crc,local});p+=46+nl+xl+cl;
 }
 if(p!==end||required.some(name=>!entries.has(name)))bad();
 // Reject overlapping or hidden data/local headers.
 let cursor=0;
 for(const e of [...entries.values()].sort((a,b)=>a.local-b.local)){if(e.local!==cursor)bad();cursor=e.start+e.comp;}
 if(cursor!==offset)bad();
 const output=new Map<string,string>();
 for(const [name,e] of entries){
  const c=raw.subarray(e.start,e.start+e.comp);
  const value=e.method===0?c:await inflate(c,e.uncomp);
  if(value.length!==e.uncomp||crc32(value)!==e.crc)bad();
  output.set(name,decoder.decode(value));
 }
 return output;
}
type Attrs=Record<string,string>;
function sax(xml:string, onOpen:(name:string,a:Attrs)=>void, onClose:(name:string)=>void, onText:(s:string)=>void){
 if(/<!DOCTYPE|<!ENTITY/i.test(xml))bad();
 let depth=0,tags=0;
 const parser=new SaxesParser({xmlns:false});
 parser.on("doctype",bad);parser.on("error",bad);
 parser.on("opentag",tag=>{
  depth++;tags++;if(depth>32||tags>MAX_ROWS*30+10000)bad();
  const name=tag.name.split(":").pop()!;
  // Never execute formula/macro/reference nodes or external links.
  if(["f","formula","externalLink","externalReference","externalReferences","oleObject","hyperlink","definedName"].includes(name))bad();
  if(tag.attributes.TargetMode==="External")bad();
  onOpen(name,tag.attributes);
 });
 parser.on("closetag",tag=>{onClose(tag.name.split(":").pop()!);depth--;});
 parser.on("text",onText);parser.on("cdata",bad);
 parser.write(xml).close();if(depth!==0)bad();
}
const noop=()=>{};
function textDoc(xml:string, capture:string){
 let depth=0,value="",active=false,result:string[]=[];
 sax(xml,(name)=>{depth++;if(name===capture){if(active)bad();active=true;value="";}},
 (name)=>{if(name===capture){if(!active)bad();active=false;result.push(value);}depth--;},
 s=>{if(active){value+=s;if(value.length>32767)bad();}});
 return result;
}
function dateIso(value:string){
 const m=/^(\d{1,2})\/(\d{1,2})\/(\d{4})(?:\s+([01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)?$/.exec(value.trim());
 const iso=m?`${m[3]}-${m[2].padStart(2,"0")}-${m[1].padStart(2,"0")}`:/^\d{4}-\d{2}-\d{2}$/.test(value)?value:null;
 if(!iso)bad();const d=new Date(iso+"T00:00:00Z");
 if(!Number.isFinite(d.getTime())||d.toISOString().slice(0,10)!==iso)bad();return iso!;
}
const number=(v:string)=>/^[0-9]+$/.test(v.trim())?v.trim().replace(/^0+/,"")||null:null;
function cnpj(v:string){const s=v.trim();if(!/^[0-9./ -]+$/.test(s))return null;const d=s.replace(/[^0-9]/g,"");return d.length===14&&d!=="0".repeat(14)?d:null;}
type Item={numero_nf:string|null,cnpj:string|null,serie:string|null,data_recebimento:string,status:string};
export async function parseMesWorkbook(raw:Uint8Array){
 const files=await unzip(raw);
 let workbookSheets=0,relationships=0,workbookTypeOverrides=0,inertBinDefaults=0,workbookId="",worksheetId="";
 for(const [name,xml] of files){
  if(name==="xl/worksheets/sheet1.xml")continue;
  sax(xml,(tag,a)=>{
   if(name==="xl/workbook.xml"&&tag==="sheet"){
    workbookSheets++;if(a.name!=="NotasFiscais-Exportacao"||a.state&&a.state!=="visible")bad();workbookId=a["r:id"]??"";
   }
   if(name==="xl/_rels/workbook.xml.rels"&&tag==="Relationship"&&String(a.Type).endsWith("/worksheet")){
    relationships++;worksheetId=a.Id??"";
    if(!["/xl/worksheets/sheet1.xml","worksheets/sheet1.xml"].includes(a.Target??""))bad();
   }
   if(name==="[Content_Types].xml"){
    const type=a.ContentType??"";
    // The real MES exporter declares an unused binary default, yet every
    // ZIP member is XML and our fixed whitelist rejects any .bin members.
    const inertBinDefault=tag==="Default"&&a.Extension==="bin"&&
       type==="application/vnd.ms-excel.sheet.binary.macroEnabled.main";
    if(inertBinDefault){ if(++inertBinDefaults>1)bad(); }
    else if(/macroEnabled|vbaProject/i.test(type))bad();
    if(tag==="Override"&&a.PartName==="/xl/workbook.xml"){
     if(type!=="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")bad();
     workbookTypeOverrides++;
    }
   }
  },noop,noop);
 }
 if(workbookSheets!==1||relationships!==1||workbookTypeOverrides!==1||!workbookId||workbookId!==worksheetId)bad();

 let rowIndex=0,lastRow=0,lastCol=0,cellCol=0,cellType="",cellValue="",activeValue=false,valueSeen=false;
 let row:string[]|null=null,headerSeen=false,openCell=false,sheetData=0,inSheetData=false;
 const result:Item[]=[];
 sax(files.get("xl/worksheets/sheet1.xml")!, (tag,a)=>{
  if(tag==="sheetData"){if(inSheetData)bad();sheetData++;inSheetData=true;}
  if(tag==="autoFilter"||tag==="mergeCell"||tag==="tablePart")bad();
  if(tag==="row"){
   if(!inSheetData||row!==null||!/^\d+$/.test(a.r??""))bad();
   rowIndex=Number(a.r);if(rowIndex!==lastRow+1||rowIndex>MAX_ROWS+1||a.hidden==="1"||a.hidden==="true")bad();
   row=Array(6).fill("");lastCol=0;lastRow=rowIndex;
  }
  if(tag==="c"){
   if(!row||openCell)bad();
   const m=/^([A-F])(\d+)$/.exec(a.r??"");
   if(!m||Number(m[2])!==rowIndex)bad();
   cellCol=m![1].charCodeAt(0)-64;if(cellCol<=lastCol)bad();lastCol=cellCol;
   cellType=a.t??"n";if(!["str","inlineStr","n"].includes(cellType))bad();
   cellValue="";valueSeen=false;openCell=true;
  }
  if((tag==="v"||tag==="t")&&openCell){
   if(activeValue||valueSeen)bad();activeValue=true;valueSeen=true;
  }
 },tag=>{
  if(tag==="sheetData"){if(row!==null)bad();inSheetData=false;}
  if(tag==="v"||tag==="t")activeValue=false;
  if(tag==="c"){
   if(!row||!openCell)bad();
   // Numbers are accepted only in NF/CNPJ and must retain exact identity;
   // MES sends all strings in the actual workbook, including the date.
   if(cellType==="n"&&cellValue&&(![3,5].includes(cellCol)||!/^\d+$/.test(cellValue)))bad();
   row![cellCol-1]=cellValue;openCell=false;
  }
  if(tag==="row"){
   if(!row||openCell)bad();
   if(!headerSeen){if(rowIndex!==1||row!.map(token).join("|")!==header.join("|"))bad();headerSeen=true;}
   else{
    const status=statuses.get(token(row![5]));if(!status)bad();
    const nf=number(row![2]);if((status==="Nota lançada"||status==="Pré-nota lançada")&&!nf)bad();
    result.push({numero_nf:nf,cnpj:cnpj(row![4]),serie:null,data_recebimento:dateIso(row![0]),status:status!});
   }
   row=null;
  }
 },(s)=>{if(activeValue){cellValue+=s;if(cellValue.length>32767)bad();}});
 if(sheetData!==1||!headerSeen||result.length<2)bad();
 const hex=[...new Uint8Array(await crypto.subtle.digest("SHA-256",raw.slice()))].map(v=>v.toString(16).padStart(2,"0")).join("");
 return {p_sha256:hex,p_registros:result,p_total_origem:result.length};
}
export async function readWorkbook(req:Request){
 const declared=Number(req.headers.get("content-length")??"0");
 if(!Number.isSafeInteger(declared)||declared>MAX_ZIP||!req.body)bad();
 const reader=req.body!.getReader(),parts:Uint8Array[]=[];let total=0;
 try{while(true){const {value,done}=await reader.read();if(done)break;total+=value.length;if(total>MAX_ZIP)bad();parts.push(value);}}
 finally{await reader.cancel().catch(()=>{});}
 const raw=new Uint8Array(total);let pos=0;for(const p of parts){raw.set(p,pos);pos+=p.length;}return raw;
}
