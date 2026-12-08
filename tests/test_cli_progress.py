from public_grants.cli import _progress_writer


def test_cli_progress_goes_to_stderr_and_respects_verbosity(capsys):
    event={'stage':'embed','status':'batch_complete','processed':32,'total':40,'reused':3}
    _progress_writer()(event)
    captured=capsys.readouterr()
    assert captured.out==''
    assert 'embed: batch_complete' in captured.err
    assert 'processed=32' in captured.err

    _progress_writer(quiet=True)(event)
    assert capsys.readouterr().err==''
    _progress_writer(verbose=True)(event)
    assert '"total": 40' in capsys.readouterr().err
