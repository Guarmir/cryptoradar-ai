# CryptoRadar — política operacional de retenção

Data: 07/12/2026. Versão para aprovação pelo responsável antes de operação comercial. Não substitui a avaliação das obrigações legais aplicáveis.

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
- Credencial temporária removida localmente; revogação remota ainda não confirmada.
- Antes de autorizar operação real: confirmar revogação, aprovar política, verificar prazos dos fornecedores, acesso administrativo de menor privilégio, procedimento de manutenção e backup recuperável, e ensaio integrado em ambiente isolado. Não executar exclusão produtiva enquanto esses controles estiverem pendentes.
