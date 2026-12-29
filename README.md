# Assinafy para LibreOffice

Extensão nativa para preparar assinaturas e acompanhar contratos no Writer,
Calc, Impress e Draw. O documento aberto é exportado para PDF, revisado
localmente e enviado à Assinafy somente após confirmação.

## Instalação

1. Instale o LibreOffice 26.8 ou posterior com Python/UNO 3.11+. No Linux,
   instale também o provedor de scripts Python quando a distribuição o separar.
2. Abra **Ferramentas → Gerenciador de extensões → Adicionar**, selecione
   `assinafy-1.6.0.oxt` e reinicie o LibreOffice.
3. Abra **Assinafy → Conectar conta** e clique em **Conectar**.

O pacote já contém o SDK Assinafy e suas dependências. A rede deve permitir
HTTPS com TLS 1.2 ou superior para `auth.assinafy.com.br`,
`api.assinafy.com.br` e `integrations.assinafy.com.br`.

Para atualizar, adicione o novo `.oxt` e reinicie. Para remover, desconecte a
conta e remova a extensão; documentos já enviados permanecem na Assinafy.

## Fluxo do documento

```mermaid
flowchart LR
    A[Documento aberto] --> B[Signatários e ordem]
    B --> C[Exportar e revisar PDF]
    C --> D[Confirmar upload]
    D --> E[Processar e consultar custo]
    E --> F[Confirmar convites]
    F --> G[Assinaturas na Assinafy]
    G --> H[Acompanhar e baixar]
```

### 1. Conectar a conta

**Conectar** abre o navegador para login, consentimento e escolha de um único
workspace. A extensão usa OAuth com PKCE e pede `documents:read`,
`documents:write` e `offline_access`; ela nunca recebe sua senha Assinafy.

Para manter a conexão entre sessões, configure uma senha mestra própria no
armazenamento de senhas do LibreOffice. Sem ela, os tokens ficam somente na
sessão. Cada renovação troca o refresh token e reinicia seu prazo de 30 dias;
após 30 dias sem uso, conecte novamente. **Desconectar** revoga a autorização e
remove os tokens locais.

### 2. Preparar os signatários

Abra o documento, escolha **Assinafy → Enviar para assinatura** e adicione nome
completo e e-mail. A extensão oferece estas verificações:

| Método | Requisitos |
| --- | --- |
| `Email` | Convite e código por e-mail. Também é possível assinar pela conta Assinafy com esse e-mail confirmado. |
| `Whatsapp` | Código e convite por WhatsApp; telefone E.164 e plano pago. |
| `DigitalCertificate` | CPF/CNPJ, recurso no plano e certificado ICP-Brasil A1/A3 do signatário. |
| `IdDocumentFaceMatchBasic` | CPF, recurso no plano, documento, foto e prova de vida no fluxo hospedado. |

`Email` notifica por e-mail e `Whatsapp` por WhatsApp. Certificado e biometria
aceitam um desses canais; cada signatário recebe exatamente um. O convite por
WhatsApp exige telefone com `+` e código do país. O e-mail continua obrigatório
para cadastrar e reutilizar contatos.

Signatários na mesma etapa assinam em paralelo. As etapas começam em 1 e não
podem ter intervalos; um signatário por certificado fica sozinho em sua etapa.
Cadastre cada e-mail uma vez. Em **Assinar como**, escolha o papel indicado
na página de certificação, por exemplo, parte ou testemunha. Use **Segundo
papel** se a mesma pessoa assinar em duas capacidades. Ela recebe um convite,
passa pela verificação uma vez e assina uma vez para os dois papéis. Escolher
**Aprovador** indica um papel no certificado e não cria uma etapa de aprovação.

A extensão verifica os dígitos de CPF e CNPJ. Certificados aceitam CNPJ
numérico ou alfanumérico. A biometria aceita somente CPF.

Mensagem e expiração são opcionais. A expiração usa RFC 3339 com fuso, como
`2030-12-31T23:59:00Z`. Escolha uma data pelo menos uma hora no futuro, até
`2106-02-07T06:28:15Z`. A extensão busca contatos pelo e-mail e preenche
apenas os dados ausentes. Se o nome, e-mail, CPF/CNPJ ou telefone salvo
divergir do confirmado, corrija o contato na Assinafy antes de enviar.

As opções abaixo começam desativadas. Confira a seleção antes de enviar.

- Em **Lembretes por e-mail**, escolha a frequência diária ou semanal nos
  planos pagos. A Assinafy envia até cinco lembretes a quem recebeu o convite
  por e-mail e ainda não assinou. Os lembretes podem consumir créditos e param
  quando o destinatário os desativa, o pedido termina ou o prazo vence.
- **Exigir rolagem até o fim antes de assinar** condiciona a assinatura à
  rolagem na página da Assinafy. A declaração fica na página de certificação.
  Ela não comprova que o signatário leu o conteúdo.
- **Exigir imagem da assinatura** só permite assinar depois que o signatário
  criar uma. Quem assina com certificado digital não precisa dela.
- **Ocultar os signatários entre si**, nos planos pagos, deixa de mostrar a cada
  um quem são os demais. Você continua vendo todos. Marque também **Ocultar
  também o número de signatários** para omitir a quantidade. O texto do
  documento não muda, e a opção não aceita signatários por certificado.

### 3. Revisar e enviar

A extensão exporta o estado atual, inclusive alterações ainda não salvas, sem
mudar o arquivo original. Confira todas as páginas na prévia; no Calc, revise
áreas de impressão e quebras. O limite é 25 MiB e 2.000 páginas.

A primeira confirmação mostra workspace, arquivo, destinatários, métodos,
canais, telefones, etapas, papéis e opções do envio. Aceitá-la envia o PDF e
consulta o custo sem criar convites. A segunda mostra também mensagem,
expiração e créditos. Somente ao aceitá-la você cria o pedido de assinatura
e envia notificações. A estimativa não reserva
saldo. O envio limita os créditos ao total confirmado; se o custo subir, consulte
o custo e confirme novamente. A API revalida plano e recursos no envio.

Se você cancelar depois do upload ou precisar regularizar o saldo ou um
pagamento pendente, use **Envios recentes → Acompanhar → Retomar
envio**. A extensão baixa e revisa o PDF original, consulta o custo novamente e
não cria outra cópia. Informe de novo os destinatários e as opções do convite.

### 4. Acompanhar e reenviar

Em **Assinafy → Envios recentes**, pesquise, navegue e escolha **Acompanhar**.
**Atualizar** consulta documento e signatários e mostra o nome do envelope
quando houver. Selecione um signatário e clique em **Papéis** para consultar
as capacidades registradas no envio. Para conferir a entrega, clique em
**Notificações**. O histórico mostra horários de envio, entrega, abertura
e falha, além da explicação de eventuais erros. A abertura pode ser automática
e não comprova a leitura. A ausência de registro também não exclui a leitura.

**Reenviar convite** atualiza o destinatário, consulta o custo e mostra e-mail,
canal, telefone e créditos antes de pedir confirmação. Uma leitura final compara
e-mail, telefone e canal; qualquer mudança exige nova confirmação. Sem um canal
retornado pela API, o reenvio fica bloqueado até a atualização. Quem já assinou
não recebe lembretes. Convites de etapas futuras aguardam a conclusão da etapa
anterior. Confira o histórico se o servidor não confirmar o reenvio.

Na biometria, `InReview` e `pending_identity_review` exigem decisão no painel
Assinafy. A extensão exibe a situação, mas documento de identidade, selfie,
decisão da revisão e chaves A1/A3 permanecem no fluxo hospedado.

Depois de falha ou timeout, atualize o documento antes de repetir: a resposta
pode ter se perdido após a operação. No upload, no cadastro de contatos e no
envio, a extensão repete uma vez com a mesma chave e recebe o resultado original,
sem duplicar nem cobrar de novo. As demais escritas não são repetidas. O ID
conhecido é conservado para recuperação.

### 5. Baixar ou excluir

**Baixar** oferece:

| Artefato | Conteúdo |
| --- | --- |
| `original` | PDF enviado. |
| `certificated` | PDF certificado pela Assinafy. |
| `certificate-page` | Página de certificação. |
| `pades` | PDF com assinaturas ICP-Brasil, quando disponível. |
| `bundle` | ZIP com os artefatos disponíveis. |

A extensão preserva arquivos locais existentes. **Excluir** exige confirmação
e só funciona quando o status atual permite. Baixe antes o que precisa guardar.
Se o documento receber um pedido de assinatura depois da confirmação, a
exclusão é bloqueada. Excluir durante a assinatura ou a revisão de identidade
cancela o pedido e notifica os signatários e o responsável. Envios agendados
para um documento excluído falharão.

Se o workspace adotar retenção automática, guarde os arquivos necessários
antes da data informada pela Assinafy. O proprietário pode restaurar um
documento ocultado pela retenção antes do apagamento, que ocorre 30 dias
depois. Essa restauração não se aplica à exclusão manual.

## Gestão de contratos

Em **Envios recentes → Acompanhar → Contrato**, cadastre contraparte, CPF/CNPJ,
valor, moeda, datas, renovação automática, prazo de renovação e aviso prévio.
Revise e confirme toda alteração. Campos vazios removem o valor; responsável,
metadados e referências externas que não aparecem no formulário são preservados.
Documentos cancelados, recusados ou vencidos não aceitam novos termos nem
novos vínculos. Os termos e vínculos existentes continuam disponíveis.

**Assinafy → Gestão de contratos** pesquisa, filtra e acompanha termos. Leituras
continuam disponíveis sem o recurso do plano; escritas dependem dele. Para
aditivo, renovação ou rescisão, abra o documento do instrumento, clique em
**Vincular**, informe o documento principal e os termos alterados. Instrumentos
pendentes podem ser editados ou desvinculados com confirmação; aplicados são
somente leitura.

**Renovar** confirma o período atual e avança o término pelo prazo configurado,
inclusive em contratos expirados. **Encerrar** aceita um motivo e preserva
documento e assinaturas; contratos encerrados não podem ser renovados. Mudanças
concorrentes exigem atualização e nova confirmação. Avisos e transições seguem
o calendário de Brasília e as preferências do responsável na Assinafy.

## Envelopes, aprovações e assinatura incorporada

Crie e gerencie envelopes no painel Assinafy. Seus documentos continuam
acessíveis em **Envios recentes**, com acompanhamento, contratos e downloads
individuais. Um documento de envelope aberto não pode ser excluído isoladamente;
confira o envelope no painel antes de cancelá-lo.

Em pedidos com aprovação prévia, todos os aprovadores devem aceitar antes da
primeira etapa de assinatura. Uma recusa interrompe o pedido. A aprovação,
a transferência de pendências pelo signatário e a substituição de signatários
pelo remetente acontecem fora da extensão. Depois de uma mudança, use
**Atualizar** para conferir os destinatários antes de reenviar um convite.

Embed atende aplicações web com um backend próprio; tokens OAuth de aplicativos
não podem criar sessões Embed. A extensão usa os convites hospedados da Assinafy.

## Segurança e solução de problemas

Credenciais ficam no armazenamento de senhas do LibreOffice; PDFs temporários
são removidos depois da prévia. A extensão não solicita acesso a templates ou
webhooks e nunca altera endpoints do workspace.

| Situação | Ação |
| --- | --- |
| Menu ausente | Confira a extensão e o provedor Python; reinicie o LibreOffice. |
| Conexão não conclui | Mantenha o LibreOffice aberto, confira a rede e conecte novamente. |
| Conexão não permanece | Configure uma senha mestra própria no LibreOffice. |
| Recursos insuficientes | Confira plano e saldo; retome o documento preparado. |
| Limite diário de e-mails | No plano gratuito, aguarde o prazo informado e retome o documento. |
| PDF inesperado | Ajuste layout, impressão ou quebras e gere outra prévia. |
| Timeout de envio | Atualize o status antes de repetir. |

Detalhes de endpoints, payloads, recuperação, desenvolvimento e webhooks estão
em [docs/INTEGRATION.md](docs/INTEGRATION.md). Consulte também a
[API Assinafy](https://api.assinafy.com.br/v1/docs), o
[SDK Python](https://github.com/assinafy/python-sdk) e o
[LibreOffice](https://www.libreoffice.org/). Licença MIT.
