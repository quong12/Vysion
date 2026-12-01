import argparse
import time

from app.evaluation.cases import TEST_CASES
from app.evaluation.extraction import extract_declarations_with_report
from app.evaluation.scoring import SCORING_VERSION, diagnose_quotes


LABELS = {
    "exact": "EXACT",
    "punctuation_only": "POINT FINAL UNIQUEMENT",
    "quotation_marks": "GUILLEMETS AUTOUR DES CITATIONS",
    "segmentation_only": "REGROUPEMENT DE CITATIONS COMPLETES",
    "context_loss": "CONTEXTE ABSENT OU SEPARE",
    "content_mismatch": "ECART DE CONTENU / SELECTION A EXAMINER",
}


def evaluate(model, *, cases=None, responder=None):
    """Mesure les propositions AVANT filtrage pour ne pas masquer les erreurs."""
    cases = TEST_CASES if cases is None else cases
    counts = dict.fromkeys((*LABELS, "error"), 0)
    counts["rejected_quotes"] = 0
    counts["total"] = len(cases)
    total_start = time.perf_counter()
    print(f"\nEvaluation du modele : {model}")
    print(f"Version du diagnostic : {SCORING_VERSION}")
    print("Corpus fictif uniquement ; aucune ecriture en memoire.")

    for index, case in enumerate(cases, start=1):
        start = time.perf_counter()
        print(f"\nTest {index}/{len(cases)} : {case['name']}")
        try:
            report = extract_declarations_with_report(
                user_text=case["message"],
                source_message_id=index,
                model=model,
                responder=responder,
            )
            diagnostic = diagnose_quotes(
                case["expected"], report.proposed_quotes,
                source_text=case["message"],
                context_rules=case.get("context_rules", ()),
                exclusion_reason=case.get("exclusion_reason"),
            )
            counts[diagnostic.kind] += 1
            counts["rejected_quotes"] += len(report.rejected_quotes)
            print("Resultat :", LABELS[diagnostic.kind])
            for note in diagnostic.notes:
                print("Diagnostic :", note)
            print("Attendu :", case["expected"])
            print("Propose :", report.proposed_quotes)
            if diagnostic.missing_quotes:
                print("References non retrouvees integralement :", list(diagnostic.missing_quotes))
            if diagnostic.unexpected_quotes:
                print("Propositions sans correspondance exacte :", list(diagnostic.unexpected_quotes))
            print("Candidats non verifies :", [c["content"] for c in report.candidates])
            if report.rejected_quotes:
                print("Rejete (vide ou absent de la source) :", report.rejected_quotes)
        except Exception as error:
            counts["error"] += 1
            print("ERREUR :", type(error).__name__, str(error))
        print(f"Duree : {time.perf_counter() - start:.1f} s")

    total = counts["total"]
    print(f"\nSCORE EXACT : {counts['exact']}/{total}")
    print(f"POINT FINAL UNIQUEMENT : {counts['punctuation_only']}/{total}")
    print(f"GUILLEMETS AUTOUR DES CITATIONS : {counts['quotation_marks']}/{total}")
    print(f"REGROUPEMENT DE CITATIONS COMPLETES : {counts['segmentation_only']}/{total}")
    print(f"CONTEXTE ABSENT OU SEPARE : {counts['context_loss']}/{total}")
    print(f"ECARTS DE CONTENU / SELECTION : {counts['content_mismatch']}/{total}")
    print(f"ERREURS TECHNIQUES / FORMAT : {counts['error']}/{total}")
    print(f"CITATIONS REJETEES PAR LE FILTRE : {counts['rejected_quotes']}")
    print(f"DUREE TOTALE : {time.perf_counter() - total_start:.1f} s")
    print("Ces diagnostics ne valident ni le sens ni l'attribution d'une memoire.")
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="Comparer les extractions sur un corpus fictif.")
    parser.add_argument("model", help="Nom du modele Ollama local")
    parser.add_argument("--limit", type=int, default=len(TEST_CASES), help="Nombre de scenarios a executer")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= len(TEST_CASES):
        parser.error(f"--limit doit etre compris entre 1 et {len(TEST_CASES)}")
    counts = evaluate(args.model, cases=TEST_CASES[:args.limit])
    return 1 if counts["error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
