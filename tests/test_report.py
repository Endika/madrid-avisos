from madrid_avisos.application.report import Action, Outcome, summary


def test_a_dry_run_says_nothing_was_sent():
    outcomes = [Outcome("Calle Mayor, 26", Action.CREATED, simulated=True)]

    assert summary(outcomes, dry_run=True) == (
        "Avisos de limpieza (simulado, no se ha enviado nada)\n"
        "• Calle Mayor, 26: aviso nuevo, simulado"
    )
