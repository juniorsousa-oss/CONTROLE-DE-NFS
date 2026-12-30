
-- Executado depois dos testes originais no mesmo PostgreSQL descartável.
\ir ../supabase/migrations/20261230_nf_mes_manual_overlay.sql

do $$
declare before_result jsonb; after_result jsonb; r jsonb; raw_rows jsonb; base_id bigint;
  d date:=(now() at time zone 'America/Sao_Paulo')::date-1;
  base_at timestamptz:=now()-interval '4 minutes';
  manual_at timestamptz:=now()-interval '2 minutes';
  a uuid; b uuid; fiscal_stats jsonb;
begin
  select stats into fiscal_stats from public.nf_mrp_carga_atual;
  insert into public.nf_processamentos(numero_nf,cnpj_fornecedor,serie,fornecedor_padrao,natureza,tipo_documento,enviado_em,lancamento_verificado_em)
  values('70001','12345678000190','1','Overlay positivo','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '3 days',now()-interval '1 hour')
  returning id into a;
  insert into public.nf_processamentos(numero_nf,cnpj_fornecedor,serie,fornecedor_padrao,natureza,tipo_documento,enviado_em,lancamento_verificado_em)
  values('70002','12345678000190','1','Overlay negativo','COMPRA DE MATERIA PRIMA','NF-e',now()-interval '3 days',now()-interval '1 hour')
  returning id into b;
  r:=public.nf_registrar_mes_lancadas(base_at,repeat('7',64),true,
      jsonb_build_array(jsonb_build_object('numero_nf','70000','cnpj','12345678000190','data_recebimento',d,'status','Nota lançada')),1);
  base_id:=(r->>'carga_id')::bigint;
  before_result:=public.nf_email_segunda_conferencia(now());
  if before_result->>'status'<>'OK' or not (before_result->'elegiveis_ids' ? a::text)
   or not (before_result->'elegiveis_ids' ? b::text) then raise exception 'Erro baseline overlay: %', before_result; end if;
  raw_rows:=jsonb_build_array(
     jsonb_build_object('numero_nf','70000','cnpj','12345678000190','data_recebimento',d,'status','Nota cancelada'),
     jsonb_build_object('numero_nf','070001','cnpj','12.345.678/0001-90','data_recebimento',d,'status','Nota lançada'),
     jsonb_build_object('numero_nf','70002','cnpj','12345678000190','data_recebimento',d,'status','Pré-nota lançada'));
  r:=public.nf_registrar_mes_manual_overlay(repeat('8',64),raw_rows-0,2);
  if r->>'status'<>'COBERTURA_NAO_COMPROVADA' or not (r->'reasons' ? 'CONTINUIDADE_HISTORICA_NAO_COMPROVADA') then raise exception 'Truncado/continuidade: %',r;end if;
  r:=public.nf_registrar_mes_manual_overlay(repeat('8',64),raw_rows,3);
  if r->>'status'<>'RECEBIDA' or (r->>'somente_supressao')::bool is not true then raise exception 'Overlay não gravado: %',r;end if;
  r:=public.nf_registrar_mes_manual_overlay(repeat('8',64),raw_rows,3);
  if r->>'status'<>'JA_RECEBIDA' then raise exception 'Overlay não idempotente: %',r;end if;
  after_result:=public.nf_email_segunda_conferencia(now());
  if after_result->>'status'<>'OK' or (after_result->'elegiveis_ids' ? a::text)
      or not (after_result->'elegiveis_ids' ? b::text)
      or (after_result->>'carga_id')::bigint<>base_id
      or (after_result->>'quantidade_elegivel')::int<>(before_result->>'quantidade_elegivel')::int-1
  then raise exception 'Overlay alterou cobertura ou não suprimiu positivo: %',after_result;end if;
  r:=public.nf_registrar_mes_manual_overlay(repeat('c',64),jsonb_build_array(raw_rows->2,raw_rows->1,raw_rows->0),3);
  if r->>'status'<>'JA_RECEBIDA' or (select count(*) from public.nf_mes_manual_overlays)<>1 then
   raise exception 'Reordenação/metadados não deveria renovar observação';end if;
  update public.nf_mrp_carga_atual set stats=jsonb_build_object('sts_source_token','v118','sts_digitacao_max',(d-7)::text);
  after_result:=public.nf_email_segunda_conferencia(now());
  if after_result->>'status'<>'STSUP01_DEFASADO' or (after_result->>'quantidade_elegivel')::int<>0
  then raise exception 'Overlay liberou fiscal defasado: %',after_result;end if;
  update public.nf_mrp_carga_atual set stats=fiscal_stats;
  r:=public.nf_registrar_mes_lancadas(now()+interval '1 second',repeat('9',64),true,
      jsonb_build_array(jsonb_build_object('numero_nf','70000','cnpj','12345678000190','data_recebimento',d,'status','Nota lançada')),1);
  after_result:=public.nf_email_segunda_conferencia(now()+interval '2 seconds');
  if not (after_result->'elegiveis_ids' ? a::text) then raise exception 'Overlay antigo prevaleceu sobre fonte integral mais nova';end if;
  r:=public.nf_registrar_mes_lancadas(now()+interval '2 seconds',repeat('a',64),false,
      jsonb_build_array(jsonb_build_object('numero_nf','70000','cnpj','12345678000190','data_recebimento',d,'status','Nota lançada')),1);
  after_result:=public.nf_email_segunda_conferencia(now()+interval '3 seconds');
  if after_result->>'status'<>'COBERTURA_MES_INCOMPLETA' or (after_result->>'quantidade_elegivel')::int<>0
  then raise exception 'Overlay liberou cobertura parcial: %',after_result;end if;
  r:=public.nf_registrar_mes_manual_overlay(repeat('b',64),raw_rows,3);
  if r->>'status'<>'COBERTURA_NAO_COMPROVADA' then raise exception 'Aceitou overlay sem integral';end if;
  -- Outside automation hours, the newest integral is older than 90 min.
  -- It validates historical continuity for manual upload/Pré-notas only.
  update public.nf_mes_lancadas_cargas set extraido_em=extraido_em-interval '3 hours';
  r:=public.nf_registrar_mes_lancadas(now()-interval '2 hours',repeat('d',64),true,
      jsonb_build_array(jsonb_build_object('numero_nf','70000','cnpj','12345678000190','data_recebimento',d,'status','Nota lançada')),1);
  raw_rows:=raw_rows||jsonb_build_array(jsonb_build_object('numero_nf','70003','cnpj','12345678000190','data_recebimento',d,'status','Aguardando suprimentos'));
  r:=public.nf_registrar_mes_manual_overlay(repeat('e',64),raw_rows,4);
  if r->>'status'<>'RECEBIDA' or (r->>'somente_supressao')::bool is not true then
    raise exception 'A entrada manual noturna não foi aceita: %',r;end if;
  after_result:=public.nf_email_segunda_conferencia(now());
  if after_result->>'status'<>'CARGA_MES_DEFASADA' or (after_result->>'quantidade_elegivel')::int<>0 then
    raise exception 'Entrada manual noturna liberou cobertura vencida: %',after_result;end if;
  r:=public.nf_registrar_mes_lancadas(now()+interval '1 second',repeat('f',64),true,
      jsonb_build_array(jsonb_build_object('numero_nf','70000','cnpj','12345678000190','data_recebimento',d,'status','Nota lançada')),1);
  after_result:=public.nf_email_segunda_conferencia(now()+interval '2 seconds');
  if not (after_result->'elegiveis_ids' ? a::text) then raise exception 'Overlay noturno sobrepôs nova fonte integral';end if;
  -- Beyond seven days the evidence is too historical even for manual input.
  update public.nf_mes_lancadas_cargas set extraido_em=extraido_em-interval '8 days';
  r:=public.nf_registrar_mes_manual_overlay(repeat('0',64),raw_rows,4);
  if r->>'status'<>'COBERTURA_NAO_COMPROVADA' then raise exception 'Aceitou referência histórica vencida';end if;
  if exists(select 1 from public.nf_processamentos where lancado_em is not null) then raise exception 'Overlay gravou escrituração';end if;
end$$;

set role anon;
do $$begin
 begin perform public.nf_registrar_mes_manual_overlay(repeat('a',64),'[]'::jsonb,2);
   raise exception 'ROLE INDEVIDA';
 exception when insufficient_privilege then null;end;
 begin perform count(*) from public.nf_mes_manual_overlay_itens;
   raise exception 'LEITURA INDEVIDA';
 exception when insufficient_privilege then null;end;
end$$;
reset role;
select 'MES_MANUAL_OVERLAY_OK';
