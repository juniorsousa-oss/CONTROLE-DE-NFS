# CONTROLE DE NFs — SETTA

Aplicativo Streamlit para automatizar o fluxo operacional de Notas Fiscais sem armazenar os PDFs no Supabase.

## Fluxo NF-e

1. upload em lote dos PDFs;
2. leitura do DANFE e OCR como contingência;
3. extração da chave NF-e, CNPJ, número, série e primeiro vencimento;
4. vínculo do fornecedor pela base cadastral;
5. conferência obrigatória antes da renomeação;
6. preenchimento/validação da natureza interna;
7. cruzamento opcional com pré-notas e prioridade MRP;
8. renomeação no padrão "VENC. DD.MM - NUMERO - FORNECEDOR.pdf";
9. geração de ZIPs separados por natureza e por prioridade;
10. gravação dos metadados no Supabase e consulta no Dashboard.

## ZIPs

Padrão atual de teste:

- "DD-MM-AAAA - NOTAS FISCAIS - MP.zip"
- "DD-MM-AAAA - NOTAS FISCAIS - MP - PRIORIDADE.zip"

O padrão poderá ser refinado depois da validação operacional.

## Fornecedores

O cadastro não possui edição manual. A nova planilha passa por validação e, quando aprovada, substitui integralmente a base anterior.

Validações atuais:

- CNPJ com 14 dígitos e dígitos verificadores válidos;
- nome obrigatório;
- duplicidades consolidadas quando o nome é o mesmo;
- bloqueio de CNPJ duplicado associado a nomes diferentes;
- prévia da carga antes da substituição.

## Pré-notas

A tela Validação Pré-notas aceita CSV/XLSX, permite mapear as colunas do relatório e confronta os números das NFs com o histórico de documentos processados.

## Prioridade MRP

A tela Prioridade MRP cruza:

Produto urgente do MRP -> Produto no relatório de NFs -> Número da NF -> PDF processado

Se qualquer item de uma NF estiver na lista urgente, a NF inteira recebe prioridade e é separada em ZIP próprio da respectiva natureza.

## Dashboard

Registra e permite consultar:

- número da NF;
- fornecedor;
- vencimento;
- natureza;
- vínculo com pré-nota;
- prioridade MRP;
- data/hora do processamento;
- criação do PDF/ZIP;
- envio;
- operador.

A tabela filtrada pode ser exportada para Excel.

## Supabase

As tabelas e RPCs estão em supabase_schema.sql. Nenhum PDF é armazenado no Supabase.

O aplicativo procura a chave em:

- SUPABASE_ANON_KEY
- SUPABASE_KEY
- SUPABASE_PUBLISHABLE_KEY

Configure uma dessas chaves nos Secrets do Streamlit. A URL do projeto já está parametrizada no código.

## Executar localmente

pip install -r requirements.txt
streamlit run streamlit_app.py

Para OCR local, instale também o Tesseract. No Streamlit Community Cloud, packages.txt contém os pacotes do sistema.

## CT-e e XML

O módulo CT-e está reservado e será ativado após validação com documentos reais.

A geração de DANFE diretamente de XML/chave de acesso permanece como etapa avançada, dependente da confirmação do formato disponível no relatório do Protheus.


## API de Materiais — Gestão de Entregas

O relatório de **Materiais** pode ser alimentado automaticamente pelo app Gestão de Entregas.

A origem corresponde ao mesmo conjunto que antes era exportado manualmente:
- menu **Materiais** do Gestão de Entregas;
- filtro **PENDÊNCIA SEM ESTOQUE**;
- campos usados pelo motor MRP: **Projeto**, **Produto** e **Data CM**.

A API mantém uma carga ativa e o histórico de cargas no Supabase. O Controle de NFs usa a carga ativa como fonte principal e mantém o upload manual do relatório de Materiais apenas como contingência.

A nova carga é gerada automaticamente quando o Gestão de Entregas atualiza o Cronograma/MRP ou uma alteração operacional modifica o conjunto de OPs elegíveis.

A alimentação do acervo XML foi centralizada em [Monitor de APIs](https://monitorapisetta.streamlit.app/) → Banco de Dados → Pré-notas, junto com MES e NF/STSUP01, sem login para incluir. Consulta, download e administração do acervo continuam privados. Os envios não substituem XMLs já armazenados. A vinculação operacional de XMLs aos lotes permanece neste aplicativo.

O menu principal do Controle de NFs não exibe mais a Biblioteca XML. A consulta e gestão de permissões do acervo permanecem em Configurações → Consultar acervo XML e permissões, com autenticação original.
