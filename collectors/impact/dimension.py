"""
Impact Dimension Collector

CASS Sustainability Metrics Report v3 - Section 4.1

The Impact dimension assesses the influence of software based on its adoption,
citation, and integration into research workflows.

Sub-categories (4.1.1 - 4.1.2):
- 4.1.1 Software Citation and Adoption
- 4.1.2 Field Research Impact
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from collectors.dimension import DimensionCollector, for_metrics_json, sub_result_metrics

logger = logging.getLogger(__name__)


class ImpactDimensionCollector(DimensionCollector):
    """Collector for Impact dimension metrics (CASS Report Section 4.1).

    Impact has a single sub-collector (citations) and no per-collector
    toggles; the dimension score is the citation score.
    """

    dimension = "impact"

    async def collect(self, package: Dict[str, Any]) -> Dict[str, Any]:
        if not self.enabled:
            return self.empty_result()

        logger.info(f"Collecting Impact dimension for {package['name']}")

        forge = self.forge_for(package)
        if forge is not None:
            try:
                from collectors.impact.citation import CitationMetricCollector

                result = await CitationMetricCollector(self.config, forge).collect(package)
                score = result.get("score") if isinstance(result, dict) else None
                scored = isinstance(score, (int, float)) and not isinstance(score, bool)
                return {
                    "dimension": "impact",
                    "score": score if scored else 0,
                    "max_score": 100.0,
                    "sub_results": result,
                    # Like the other dimensions': what the score was taken
                    # over. Empty when citations produced no score, so the
                    # overall score leaves Impact out.
                    "score_components": {"citation": score} if scored else {},
                }
            except Exception as e:
                logger.error(f"Citation collection failed for {package['name']}: {e}")

        return self.placeholder(package)

    def credit_dependents(self, result: Dict[str, Any], ecosystem: Dict[str, Any]) -> Dict[str, Any]:
        """`result` with the citation score's Dependent Packages input taken
        from the Ecosystem dimension's 4.2.7 Collaboration result (see
        citation.credit_dependents). The orchestrator calls this once both
        dimensions have run; they run concurrently."""
        citation = result.get("sub_results")
        if not isinstance(citation, dict) or not citation.get("sub_metrics"):
            return result
        from collectors.impact.citation import credit_dependents

        collaboration = ((ecosystem or {}).get("sub_results") or {}).get("collaboration")
        return self._with_citation(result, credit_dependents(citation, collaboration))

    def carry_forward(self, result: Dict[str, Any],
                      earlier: List[Tuple[str, Dict[str, Any]]]) -> Dict[str, Any]:
        """`result` with the citation inputs this run couldn't collect taken
        from earlier days (see citation.carry_forward). `earlier` is
        (YYYY-MM-DD, citation sub_metrics) pairs, newest first."""
        citation = result.get("sub_results")
        if not earlier or not isinstance(citation, dict) or not citation.get("sub_metrics"):
            return result
        from collectors.impact.citation import carry_forward

        return self._with_citation(result, carry_forward(citation, earlier))

    @staticmethod
    def _with_citation(result: Dict[str, Any], citation: Dict[str, Any]) -> Dict[str, Any]:
        """`result` with `citation` as its citation result and score."""
        score = citation.get("score")
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            return result
        return {**result, "sub_results": citation, "score": score,
                "score_components": {"citation": score}}

    def raw_metrics(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """Impact's sub_results is the citation result itself, so it goes
        under `citation`, matching the other dimensions' layout."""
        metrics: Dict[str, Any] = {"score": result.get("score")}
        if result.get("sub_results"):
            metrics["citation"] = sub_result_metrics(result["sub_results"])
        return for_metrics_json(metrics)

    def placeholder(self, package: Dict[str, Any]) -> Dict[str, Any]:
        """The result when citations couldn't be collected: a zero score
        the report marks as a placeholder."""
        return {
            **self.empty_result(),
            "metadata": {
                "status": "placeholder",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "package_name": package.get("name"),
                "description": "Measures software citation, adoption, and field research impact",
                "sub_categories": [
                    "Software Citation and Adoption",
                    "Field Research Impact",
                ],
            },
        }
