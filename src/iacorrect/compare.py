"""Head-to-head A/B comparison: Indexed (iacorrect) vs Unindexed OpenCode-style agent."""

from __future__ import annotations

import json
from dataclasses import dataclass

from iacorrect.agent_unindexed import explore_unindexed
from iacorrect.analyzer import analyze_issue
from iacorrect.config import Settings


@dataclass
class ComparisonTicket:
    id: str
    title: str
    prompt: str
    targets: list[tuple[str, ...]]
    fact_checks: list[tuple[str, tuple[str, ...]]]


TICKETS: list[ComparisonTicket] = [
    ComparisonTicket(
        id="T1",
        title="OAuth2 refresh_token écrasé par null",
        prompt=(
            "Lors du rafraîchissement d'un token OAuth 2.0, si le serveur ne renvoie pas "
            "de nouveau refresh_token dans sa réponse JSON, l'ancien refresh_token est écrasé par null."
        ),
        targets=[
            ("OAuth2AccessTokenJsonExtractor.java",),
            ("OAuth20Service.java",),
        ],
        fact_checks=[
            ("createRefreshTokenRequest", ("createrefreshtokenrequest",)),
            ("createToken", ("createtoken",)),
            (
                "immutability/subtype",
                ("immuable", "immutable", "withrefreshtoken", "openidoauth2accesstoken"),
            ),
        ],
    ),
    ComparisonTicket(
        id="T2",
        title="OIDC validation (FR sans noms de classes)",
        prompt=(
            "Lors de la connexion OpenID Connect, comment sont vérifiées l'expiration temporelle "
            "et la valeur anti-rejeu du jeton d'identité, et que se passe-t-il si la signature "
            "cryptographique ne correspond à aucune clé publique en cache ?"
        ),
        targets=[
            ("IdTokenValidator.java",),
            ("DefaultOidcKeyCache.java", "OidcKeyCache.java"),
            ("JwtSignatureVerifier.java", "DefaultSignatureVerifier.java"),
        ],
        fact_checks=[
            ("validateBaseClaims", ("validatebaseclaims",)),
            ("reloadKeys", ("reloadkeys",)),
            ("OidcKeyCache", ("oidckeycache", "defaultoidckeycache")),
        ],
    ),
    ComparisonTicket(
        id="T3",
        title="DPoP en pur vocabulaire métier FR (sans sigle)",
        prompt=(
            "Comment les requêtes HTTP sortantes sont-elles automatiquement signées avec une preuve "
            "cryptographique liée à la clé du client pour empêcher la réutilisation d'un jeton d'accès volé ?"
        ),
        targets=[
            ("OAuth20RequestSigner.java",),
            ("DPoPInterceptor.java",),
            ("DefaultDPoPProofCreator.java", "DPoPProofCreator.java"),
        ],
        fact_checks=[
            ("OAuth20RequestSigner", ("oauth20requestsigner",)),
            ("intercept", ("intercept(", "setdpopproof")),
            ("jwk+ath", ("ath",)),
        ],
    ),
]


def _score_targets(diagnosis: str, targets: list[tuple[str, ...]]) -> tuple[int, int]:
    hits = 0
    for aliases in targets:
        if any(
            (name in diagnosis) or (name.removesuffix(".java") in diagnosis) for name in aliases
        ):
            hits += 1
    return hits, len(targets)


def _score_facts(diagnosis: str, checks: list[tuple[str, tuple[str, ...]]]) -> tuple[int, int]:
    low = diagnosis.lower()
    hits = 0
    for _label, terms in checks:
        if any(t in low for t in terms):
            hits += 1
    return hits, len(checks)


def run_comparison(settings: Settings, max_turns: int = 12) -> dict:
    """Run all comparison tickets on both indexed and unindexed modes."""
    assert settings.project_root is not None

    rows: list[dict] = []
    totals = {
        "indexed": {
            "hits": 0,
            "targets": 0,
            "fact_hits": 0,
            "fact_total": 0,
            "llm_calls": 0,
            "tool_calls": 0,
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "peak_prompt_tokens": 0,
            "elapsed_s": 0.0,
        },
        "unindexed": {
            "hits": 0,
            "targets": 0,
            "fact_hits": 0,
            "fact_total": 0,
            "llm_calls": 0,
            "tool_calls": 0,
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "peak_prompt_tokens": 0,
            "elapsed_s": 0.0,
        },
    }

    for ticket in TICKETS:
        print(f"Running {ticket.id}: {ticket.title}...")
        res_idx = analyze_issue(ticket.prompt, settings, top_k=12)
        h_idx, t_idx = _score_targets(res_idx["diagnosis"], ticket.targets)
        fh_idx, ft_idx = _score_facts(res_idx["diagnosis"], ticket.fact_checks)

        res_un = explore_unindexed(ticket.prompt, settings, max_turns=max_turns)
        h_un, t_un = _score_targets(res_un["diagnosis"], ticket.targets)
        fh_un, ft_un = _score_facts(res_un["diagnosis"], ticket.fact_checks)

        for key, res, hits, tot, fhits, ftot in (
            ("indexed", res_idx, h_idx, t_idx, fh_idx, ft_idx),
            ("unindexed", res_un, h_un, t_un, fh_un, ft_un),
        ):
            m = res["metrics"]
            totals[key]["hits"] += hits
            totals[key]["targets"] += tot
            totals[key]["fact_hits"] += fhits
            totals[key]["fact_total"] += ftot
            totals[key]["llm_calls"] += m["llm_calls"]
            totals[key]["tool_calls"] += m["tool_calls"]
            totals[key]["prompt_tokens"] += m["prompt_tokens"]
            totals[key]["cached_tokens"] += m["cached_tokens"]
            totals[key]["completion_tokens"] += m["completion_tokens"]
            totals[key]["total_tokens"] += m["total_tokens"]
            totals[key]["peak_prompt_tokens"] = max(
                totals[key]["peak_prompt_tokens"], m["peak_prompt_tokens"]
            )
            totals[key]["elapsed_s"] = round(totals[key]["elapsed_s"] + m["elapsed_s"], 2)

        rows.append(
            {
                "id": ticket.id,
                "title": ticket.title,
                "indexed": {
                    "hits": h_idx,
                    "targets": t_idx,
                    "fact_hits": fh_idx,
                    "fact_total": ft_idx,
                    "metrics": res_idx["metrics"],
                    "pass1": res_idx["pass1"],
                    "candidates": res_idx.get("candidates", []),
                    "tool_trace": res_idx.get("tool_trace", []),
                    "diagnosis": res_idx["diagnosis"],
                },
                "unindexed": {
                    "hits": h_un,
                    "targets": t_un,
                    "fact_hits": fh_un,
                    "fact_total": ft_un,
                    "metrics": res_un["metrics"],
                    "files_read": res_un.get("files_read", []),
                    "tool_trace": res_un["tool_trace"],
                    "diagnosis": res_un["diagnosis"],
                },
            }
        )

    out = {"tickets": rows, "totals": totals}
    out_path = settings.project_root / "data" / "compare_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False))
    return out
