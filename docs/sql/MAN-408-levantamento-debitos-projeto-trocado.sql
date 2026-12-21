-- MAN-408 — levantamento SÓ DE LEITURA: projetos que já trocaram de cliente com débito de horas ainda
-- no contrato do cliente antigo (trocas feitas antes da correção, quando o débito não acompanhava o projeto).
--
-- Não altera nada: roda numa transação READ ONLY e termina em ROLLBACK. Como rodar (no servidor do Plane):
--   psql "$DATABASE_URL" -f MAN-408-levantamento-debitos-projeto-trocado.sql
--
-- Mesmas regras do código (plane/utils/conjo_billing.py, hours_to_follow):
--   * débito aberto = linha "debit" sem estorno;
--   * só chamados que tiram o cliente do projeto (sem cliente escolhido no card, conjo_issue_clients);
--   * manutenção e interno não descontam do pacote e ficam de fora;
--   * o débito está "fora do lugar" quando o contrato dele é de um cliente diferente do cliente atual do projeto.
--
-- Colunas de "horas_que_voltariam_hoje": quanto o estorno devolveria hoje ao cliente antigo (só lotes ainda
-- válidos de contrato ativo; o resto se perde, decisão de 21/12/2026). Serve para conversar com o cliente antes
-- de corrigir qualquer dado: a correção em si é religar o projeto pela tela/MCP depois do deploy, nunca por SQL.

BEGIN TRANSACTION READ ONLY;

WITH hoje AS (
    SELECT (now() AT TIME ZONE 'America/Sao_Paulo')::date AS dia
),
cliente_do_projeto AS (
    SELECT cp.project_id, cp.client_id
    FROM conjo_client_projects cp
    WHERE cp.deleted_at IS NULL
),
debitos_abertos AS (
    SELECT d.*
    FROM conjo_hour_ledger d
    WHERE d.kind = 'debit'
      AND d.deleted_at IS NULL
      AND NOT EXISTS (
          SELECT 1 FROM conjo_hour_ledger r
          WHERE r.reversed_entry_id = d.id AND r.deleted_at IS NULL
      )
),
fora_do_lugar AS (
    SELECT
        p.identifier                                   AS projeto,
        p.identifier || '-' || i.sequence_id           AS chamado,
        i.name                                         AS titulo,
        atual.name                                     AS cliente_atual_do_projeto,
        antigo.name                                    AS cliente_do_debito,
        c.name                                         AS contrato_do_debito,
        c.is_active                                    AS contrato_ativo,
        -d.hours                                       AS horas_debitadas,
        d.occurred_on                                  AS debitado_em,
        d.budget_id                                    AS orcamento,
        (
            SELECT COALESCE(SUM((a ->> 'hours')::numeric), 0)
            FROM jsonb_array_elements(COALESCE(d.allocations, '[]'::jsonb)) a
            JOIN conjo_hour_ledger lote ON lote.id = (a ->> 'lot')::uuid
            WHERE c.is_active
              AND (lote.expires_on IS NULL OR lote.expires_on >= (SELECT dia FROM hoje))
        )                                              AS horas_que_voltariam_hoje,
        CASE WHEN cdp.client_id IS NULL
             THEN 'projeto sem cliente hoje (horas ficam com o antigo pela regra nova)'
             ELSE 'trocado: o débito deveria estar no cliente atual'
        END                                            AS situacao,
        d.id                                           AS debito_id,
        i.id                                           AS chamado_id
    FROM debitos_abertos d
    JOIN issues i                    ON i.id = d.issue_id
    JOIN projects p                  ON p.id = i.project_id
    JOIN conjo_client_contracts c    ON c.id = d.contract_id
    JOIN conjo_clients antigo        ON antigo.id = c.client_id
    LEFT JOIN cliente_do_projeto cdp ON cdp.project_id = i.project_id
    LEFT JOIN conjo_clients atual    ON atual.id = cdp.client_id
    WHERE NOT EXISTS (
              SELECT 1 FROM conjo_issue_clients ic
              WHERE ic.issue_id = i.id AND ic.deleted_at IS NULL
          )
      AND NOT EXISTS (
              SELECT 1 FROM issue_work_kinds k
              WHERE k.issue_id = i.id AND k.deleted_at IS NULL AND k.kind IN ('maintenance', 'internal')
          )
      AND (cdp.client_id IS NULL OR cdp.client_id <> c.client_id)
)
SELECT * FROM fora_do_lugar ORDER BY situacao DESC, projeto, debitado_em, chamado;

-- Resumo por projeto (mesmo critério).
WITH cliente_do_projeto AS (
    SELECT cp.project_id, cp.client_id FROM conjo_client_projects cp WHERE cp.deleted_at IS NULL
)
SELECT
    p.identifier                                  AS projeto,
    atual.name                                    AS cliente_atual_do_projeto,
    antigo.name                                   AS cliente_do_debito,
    COUNT(DISTINCT d.issue_id)                    AS chamados,
    COUNT(*)                                      AS debitos,
    SUM(-d.hours)                                 AS horas
FROM conjo_hour_ledger d
JOIN issues i                    ON i.id = d.issue_id
JOIN projects p                  ON p.id = i.project_id
JOIN conjo_client_contracts c    ON c.id = d.contract_id
JOIN conjo_clients antigo        ON antigo.id = c.client_id
LEFT JOIN cliente_do_projeto cdp ON cdp.project_id = i.project_id
LEFT JOIN conjo_clients atual    ON atual.id = cdp.client_id
WHERE d.kind = 'debit'
  AND d.deleted_at IS NULL
  AND NOT EXISTS (SELECT 1 FROM conjo_hour_ledger r WHERE r.reversed_entry_id = d.id AND r.deleted_at IS NULL)
  AND NOT EXISTS (SELECT 1 FROM conjo_issue_clients ic WHERE ic.issue_id = i.id AND ic.deleted_at IS NULL)
  AND NOT EXISTS (
          SELECT 1 FROM issue_work_kinds k
          WHERE k.issue_id = i.id AND k.deleted_at IS NULL AND k.kind IN ('maintenance', 'internal')
      )
  AND (cdp.client_id IS NULL OR cdp.client_id <> c.client_id)
GROUP BY p.identifier, atual.name, antigo.name
ORDER BY p.identifier;

ROLLBACK;
