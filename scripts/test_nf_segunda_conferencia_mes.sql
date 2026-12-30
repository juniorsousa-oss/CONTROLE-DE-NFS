\set ON_ERROR_STOP on
-- Ambiente descartável do CI. Nenhuma integração real ou webhook.
create role anon;
create role authenticated;
create role service_role;
create schema vault;
create table vault.decrypted_secrets(name text,decrypted_secret text);
create schema net;
create function net.http_post(url text,body jsonb,headers jsonb,timeout_milliseconds integer)
 returns bigint language plpgsql as $$begin raise exception 'Envio externo proibido em teste';end;$$;
create table public.setta_consumer_sync_state(consumer_key text,source_key text,version_token text,status text,synced_at timestamptz,source_updated_at timestamptz);
create table public.data_sources(source_key text,version integer,last_update_at timestamptz,status text);
create table public.nf_mrp_carga_atual(stats jsonb);
create table public.nf_email_controle(singleton boolean,producao_ativa boolean,producao_inicio timestamptz,versao_baseline text,
 piloto_ativo boolean,piloto_inicio timestamptz,piloto_ate timestamptz,piloto_baseline text);
create table public.nf_email_notificacoes(id uuid primary key default gen_random_uuid(),modo text,
 source_version text,data_local date,status text,destinatarios text,cc text,qtd_nfs integer,nf_ids jsonb,
 iniciado_em timestamptz default now());
create table public.nf_processamentos(id uuid primary key default gen_random_uuid(),
 numero_nf text,cnpj_fornecedor text,serie text,fornecedor_padrao text,natureza text,tipo_documento text,empresa_sigla text default 'SEN',
 enviado_em timestamptz,lancado_em timestamptz,lancamento_verificado_em timestamptz,
 lancamento_conferencia_pendente boolean,arquivo_final text,arquivo_original text);
create function public.nf_eh_dia_util(p_data date) returns boolean language sql stable
 as $$select extract(isodow from p_data) between 1 and 5 and to_char(p_data,'MM-DD') not in ('12-25','01-01')$$;
create function public.nf_prazo_natureza_elegivel(p_tipo text,p_natureza text) returns boolean language sql immutable
 as $$select p_tipo='NF-e' and p_natureza in ('COMPRA DE MATERIA PRIMA','EPI GERA ESTOQUE')$$;
create function public.nf_prazo_vencimento_24h(p_enviado_em timestamptz) returns timestamptz language sql immutable
 as $$select p_enviado_em+interval '24 hours'$$;
create function public.nf_dias_atraso_uteis(p_vencimento timestamptz,p_referencia timestamptz) returns integer language sql immutable
 as $$select greatest(0,ceil(extract(epoch from (p_referencia-p_vencimento))/86400)::integer)$$;

\ir ../supabase/migrations/20261230_nf_segunda_conferencia_mes.sql

insert into public.nf_email_controle values(true,true,now()-interval '7 days','v117',false,null,null,null);
insert into public.setta_consumer_sync_state values('controle_nfs','nf','v118','ATUALIZADO',now()-interval '1 hour',now()-interval '2 hours');
insert into public.data_sources select 'nf',118,source_updated_at,'ATUALIZADO' from public.setta_consumer_sync_state where source_key='nf';
insert into public.nf_mrp_carga_atual values(jsonb_build_object('sts_source_token','v118','sts_digitacao_max',
  ((now() at time zone 'America/Sao_Paulo')::date-7)::text));

-- 22 cobranças falsas reproduzidas, com documentos fictícios.
insert into public.nf_processamentos(numero_nf,cnpj_fornecedor,serie,fornecedor_padrao,natureza,tipo_documento,enviado_em,lancamento_verificado_em)
select lpad((220000+x)::text,9,'0'),'12.345.678/0001-90','01','Fornecedor fictício','COMPRA DE MATERIA PRIMA','NF-e',
 now()-interval '3 days',now()-interval '1 hour' from generate_series(0,21) x;
-- mesma NF/CNPJ de outra série, CNPJ ausente, fornecedor divergente, sem registro.
insert into public.nf_processamentos(numero_nf,cnpj_fornecedor,serie,fornecedor_padrao,natureza,tipo_documento,enviado_em,lancamento_verificado_em)
values
 ('00900','12345678000190','1','Fictício A','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '3 days',now()-interval '1 hour'),
 ('00900','12345678000190','2','Fictício A','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '3 days',now()-interval '1 hour'),
 ('00901',null,'1','Sem CNPJ','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '3 days',now()-interval '1 hour'),
 ('00902','12345678000190','1','MES sem CNPJ','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '3 days',now()-interval '1 hour'),
 ('00903','12345678000190','1','Homônimo','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '3 days',now()-interval '1 hour'),
 ('00904','12345678000190','1','Ausente','EPI GERA ESTOQUE','NF-e',now()-interval '3 days',now()-interval '1 hour'),
 ('00905','12345678000190','2','Outra série','EPI GERA ESTOQUE','NF-e',now()-interval '3 days',now()-interval '1 hour'),
 ('00906','12345678000190','1','Prazo posterior','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '24 hours 5 minutes',now()),
 ('00907','12345678000190','1','Outra empresa','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '3 days',now()-interval '1 hour');
update public.nf_processamentos set empresa_sigla='OUTRA' where numero_nf='00907';

do $$
declare
  v jsonb; v_rows jsonb; v_id bigint; v_previous date;
  v_snap_time timestamptz:=now()-interval '10 minutes'; v_count integer;
begin
  v:=public.nf_email_segunda_conferencia(now());
  if v->>'status' <> 'SEM_CARGA_MES' or (v->>'quantidade_elegivel')::int<>0 then
    raise exception 'Sem carga: %',v; end if;
  v:=public.nf_email_claim('TESTE','teste@example.invalid','');
  if v->>'status'<>'AGUARDANDO_CONFERENCIA_FONTES' then raise exception 'Claim sem MES: %',v; end if;

  select jsonb_agg(jsonb_build_object('numero_nf',(220000+x)::text,'cnpj','12345678000190','status','Nota lançada'))
    into v_rows from generate_series(0,21) x;
  v_rows:=v_rows || jsonb_build_array(
    jsonb_build_object('numero_nf','000900','cnpj','12345678000190','status','Nota lançada'),
    jsonb_build_object('numero_nf','000902','cnpj',null,'status','Nota lançada'),
    jsonb_build_object('numero_nf','000903','cnpj','98765432000199','status','Nota lançada'),
    jsonb_build_object('numero_nf','000905','cnpj','12345678000190','serie','01','status','Nota lançada'));
  -- Rejeitar contagem truncada, status de pré-nota, sem mutação.
  begin perform public.nf_registrar_mes_lancadas(v_snap_time,repeat('a',64),true,v_rows,27);
    raise exception 'Deveria rejeitar contagem';
  exception when others then if sqlerrm<>'CARGA_MES_INCOMPLETA' then raise;end if;end;
  begin perform public.nf_registrar_mes_lancadas(v_snap_time,repeat('a',64),true,
    '[{"numero_nf":"200","status":"Pré-nota lançada"}]'::jsonb,1);
    raise exception 'Deveria rejeitar status';
  exception when others then if sqlerrm<>'STATUS_MES_INVALIDO' then raise;end if;end;

  v:=public.nf_registrar_mes_lancadas(now()-interval '2 hours',repeat('b',64),true,v_rows,26);
  v:=public.nf_email_segunda_conferencia(now());
  if v->>'status'<>'CARGA_MES_DEFASADA' then raise exception 'MES antigo: %',v;end if;
  v:=public.nf_registrar_mes_lancadas(now()-interval '20 minutes',repeat('c',64),false,v_rows,26);
  v:=public.nf_email_segunda_conferencia(now());
  if v->>'status'<>'COBERTURA_MES_INCOMPLETA' then raise exception 'Cobertura parcial: %',v;end if;
  v:=public.nf_registrar_mes_lancadas(now()-interval '15 minutes',repeat('d',64),true,
      v_rows||'{"numero_nf":null,"cnpj":"12345678000190","status":"Nota lançada"}'::jsonb,27);
  if (v->>'cobertura_integral')::boolean then raise exception 'Número ausente deveria bloquear';end if;

  v:=public.nf_registrar_mes_lancadas(v_snap_time,repeat('e',64),true,v_rows,26);
  v_id:=(v->>'carga_id')::bigint;
  if (v->>'identidades_incompletas')::int<>1 then raise exception 'Identidade ausente: %',v;end if;
  v:=public.nf_registrar_mes_lancadas(v_snap_time,repeat('e',64),true,v_rows,26);
  if v->>'status'<>'JA_RECEBIDA' or (v->>'carga_id')::bigint<>v_id then raise exception 'Reenvio não idempotente';end if;
  v:=public.nf_registrar_mes_lancadas(v_snap_time+interval '1 second',repeat('e',64),true,v_rows,26);
  if (select coalesce(itens_carga_id,id) from public.nf_mes_lancadas_cargas where id=(v->>'carga_id')::bigint)
     <> (select coalesce(itens_carga_id,id) from public.nf_mes_lancadas_cargas where id=v_id)
    then raise exception 'Extração idêntica deve compartilhar itens';end if;
  v_id:=(v->>'carga_id')::bigint;
  v:=public.nf_email_segunda_conferencia(now());
  if v->>'status'<>'STSUP01_DEFASADO' or (v->>'quantidade_elegivel')::int<>0 then raise exception 'Fiscal defasado: %',v;end if;
  select count(*) into v_count from jsonb_array_elements(v->'resultados') r where r->>'status'='NOTA_LANCADA_MES';
  if v_count<>22 then raise exception 'Deveria excluir 22 notas lançadas, obteve %',v_count;end if;
  v:=public.nf_email_claim('TESTE','teste@example.invalid','');
  if v->>'status'<>'AGUARDANDO_CONFERENCIA_FONTES' then raise exception 'Claim fiscal defasado: %',v;end if;
  if exists(select 1 from public.nf_email_notificacoes) then raise exception 'Cobrança indevida';end if;

  v_previous := (now() at time zone 'America/Sao_Paulo')::date-1;
  while not public.nf_eh_dia_util(v_previous) loop v_previous:=v_previous-1;end loop;
  update public.nf_mrp_carga_atual set stats=jsonb_build_object('sts_source_token','v117','sts_digitacao_max',v_previous::text);
  v:=public.nf_email_segunda_conferencia(now());
  if v->>'status'<>'STSUP01_CORTE_NAO_AFERIDO' then raise exception 'Versão divergente: %',v;end if;
  update public.nf_mrp_carga_atual set stats=jsonb_build_object('sts_source_token','v118','sts_digitacao_max',v_previous::text);
  update public.data_sources set version=119;
  v:=public.nf_email_segunda_conferencia(now());
  if v->>'status'<>'STSUP01_CORTE_NAO_AFERIDO' then raise exception 'Versão Central não integrada: %',v;end if;
  update public.data_sources set version=118;
  v:=public.nf_email_segunda_conferencia(now());
  if v->>'status'<>'OK' or (v->>'quantidade_elegivel')::int<>3 then raise exception 'Segunda conferência válida: %',v;end if;
  select count(*) into v_count from jsonb_array_elements(v->'resultados') r where r->>'status'='SERIE_MES_AMBIGUA';
  if v_count<>2 then raise exception 'Série ambígua: %',v;end if;
  select count(*) into v_count from jsonb_array_elements(v->'resultados') r where r->>'status'='MES_ANTERIOR_AO_PRAZO';
  if v_count<>1 then raise exception 'Prazo posterior à carga: %',v;end if;
  select count(*) into v_count from jsonb_array_elements(v->'resultados') r where r->>'status'='ESCOPO_MES_INDETERMINADO';
  if v_count<>1 then raise exception 'Escopo divergente: %',v;end if;
  v:=public.nf_email_claim('TESTE','teste@example.invalid','');
  if v->>'status'<>'PRONTO' or (v->>'quantidade')::int<>3 then raise exception 'Claim válido: %',v;end if;
  if not exists(select 1 from public.nf_email_notificacoes where modo='TESTE' and mes_carga_id=v_id
     and corte_stsup01=v_previous and source_version='v118' and qtd_nfs=3)
  then raise exception 'Auditoria de dupla conferência ausente';end if;
  if public.nf_eh_dia_util((now() at time zone 'America/Sao_Paulo')::date) then
    v:=public.nf_email_claim('PRODUCAO','teste@example.invalid','');
    if v->>'status'<>'PRONTO' or (v->>'quantidade')::int<>3 then raise exception 'Claim produção: %',v;end if;
    v:=public.nf_email_claim('PRODUCAO','teste@example.invalid','');
    if v->>'status'<>'VERSAO_JA_PROCESSADA' then raise exception 'Deduplicação perdida: %',v;end if;
  end if;
  if exists(select 1 from public.nf_processamentos where lancado_em is not null) then raise exception 'Alterou escrituração';end if;
end;
$$;
-- A chave anon do aplicativo pode consultar a prévia, não ler/importar a base MES.
set role anon;
select public.nf_email_previa_segunda_conferencia()->>'status' as previa;
do $$begin
  begin perform public.nf_registrar_mes_lancadas(now(),repeat('f',64),true,'[]'::jsonb,0);
    raise exception 'ROLE INDEVIDA';
  exception when insufficient_privilege then null;end;
end$$;
reset role;
select 'NFS_MES_SEGUNDA_CONFERENCIA_OK';
