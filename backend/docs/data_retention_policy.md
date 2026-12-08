# CryptoRadar — política operacional de retenção

Data: 08/12/2026. Versão para aprovação pelo responsável antes de operação comercial. Não substitui a avaliação das obrigações legais aplicáveis.

## Critérios

| Categoria | Prazo ou critério | Controle |
|---|---|---|
| Conta e preferências | Enquanto necessárias à conta ativa | Exclusão a pedido ou fim da finalidade, ressalvadas retenções justificadas |
| Ativos monitorados | Até remoção ou exclusão da conta | Verificar resíduos associados à conta |
| Histórico individual de alertas | 90 dias | Constante ALERT_HISTORY_RETENTION_DAYS; verificar execução da limpeza e remoção na exclusão |
| Identificadores e tokens de notificação | Enquanto necessários à prestação do serviço | Invalidar/remover quando desnecessários |
| Credenciais de assinatura | Enquanto necessárias à gestão e verificação da assinatura | Armazenamento protegido; revisar consequências comerciais antes da exclusão |
| Hashes de compras de contas excluídas | Prazo individual futuro e justificado, sem prazo indefinido | Registrar finalidade, fundamento, prazo e revisão; executar purge após revisão dos vencidos |
| Suporte | Meta de descarte 90 dias após resolução, salvo necessidade documentada | Revisão manual mensal, incluindo e-mail e anexos |
| Registros comerciais/fiscais | Prazo aplicável à obrigação ou finalidade documentada | Separar registros fiscais de hashes de compra; avaliar obrigações específicas |
| Logs técnicos e backups | Prazo efetivo do fornecedor, mínimo necessário à finalidade | Conferir configuração e capacidade de descarte antes da publicação; evitar dados pessoais desnecessários |

Os 90 dias de alertas estão definidos no código; os demais critérios são políticas operacionais, não garantias de automação. Registrar prazos reais de Render, Neon, Firebase e demais armazenamentos; não inventar valores. Revisar mensalmente dados vencidos e após mudanças de finalidade. Não restaurar dados excluídos a partir de backup sem controles de reaplicação das exclusões.

## Operação

Responsável: desenvolvedor autorizado. Canal: cryptoradar.app@gmail.com. Metas internas: acusar recebimento em dois dias úteis e concluir em sete dias úteis quando possível, sem afastar prazos legais. Verificar titularidade por meio confiável; não pedir senhas ou tokens. Manter registros de atendimento restritos, sem credenciais. Seguir docs/account_deletion_procedure.md; excluir apenas com manutenção, backup protegido, revisão comercial e autorização verificadas. Em falha, manter bloqueio e analisar recuperação, sem repetição automática.

## Evidências e pendências

- PostgreSQL isolado: 3 testes aprovados (FREE/PRO, preservação de terceiros, bloqueio comercial e limpeza de alertas).
- Firebase isolado: criação, desativação, chamada de revogação, exclusão e ausência confirmadas; não testada rejeição de sessão preexistente.
- Credencial temporária removida localmente; em 08/12/2026 o console do projeto de testes mostrou nenhuma chave de usuário na conta de serviço utilizada.
- Antes de autorizar operação real: aprovar política, resolver retenção de cópias e armazenamentos adicionais, acesso administrativo de menor privilégio, procedimento de manutenção e backup recuperável, e ensaio integrado em ambiente isolado. Não executar exclusão produtiva enquanto esses controles estiverem pendentes.

## Evidências de fornecedores — 08/12/2026

- Render: workspace Hobby, instância Starter, Virginia (EUA); retenção de logs de 7 dias conforme https://render.com/docs/logging. Cópias externas, se existentes, não abrangidas.
- Neon: produção em São Paulo, janela de recuperação de 6 horas; snapshot manual de 24/10/2026, 38,11 MB, sem expiração; nenhum agendamento automático observado. Não equivale a teste de recuperação.
- Firebase: produção Spark; consultar https://firebase.google.com/support/privacy. Conforme levantamento documental, exclusão de dados de Authentication e solicitações específicas de exclusão de identificadores de instalação podem levar até 180 dias nos sistemas do fornecedor; IPs de autenticação são mantidos por algumas semanas. A exclusão da identidade não substitui a exclusão de identificadores de instalação. Confirmar mecanismos aplicáveis e não prometer descarte imediato de todas as cópias.

## Controles propostos para aprovação

- Operador único autorizado, autenticação multifator nas contas administrativas, credenciais temporárias e privilégio mínimo verificado. Confirmar titularidade por desafio autenticado ou outro método independente confiável, sem solicitar senha ou token. Se não houver método confiável disponível, bloquear execução e tratar a solicitação em canal restrito.
- Proposta de retenção de backups administrativos: até 30 dias, salvo necessidade específica documentada com data de revisão e descarte. Não é configuração atual. Revisar snapshot de outubro e segunda branch, identificar necessidade e dados pessoais, verificar recuperação isolada antes de decidir descarte; não excluir nem restaurar produção nesta etapa.
- Antes de qualquer exclusão real, comprovar backup recente recuperável em ambiente isolado e interrupção de todos os escritores/workers. Maintenance Mode por si só não comprova interrupção. Registrar evidências e plano de retomada.
- Registrar solicitações, identidade verificada, escopo, retenções justificadas, resultado e data de revisão em canal restrito; não registrar segredos.
- Aprovação do responsável e ensaio integrado isolado ainda pendentes; nenhuma exclusão produtiva autorizada por este documento.
