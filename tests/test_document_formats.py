import io
import zipfile

from public_grants.documents.formats import identify_format


def _docx_bytes():
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w') as archive:
        archive.writestr('[Content_Types].xml','<Types/>')
        archive.writestr('word/document.xml','<document/>')
    return output.getvalue()


def test_format_detection_uses_content_not_extension(tmp_path):
    fixtures={
        'pdf':(b'%PDF-1.7\nfixture',None,'unknown'),
        'docx':(_docx_bytes(),None,'docx'),
        'html':(b'<!doctype html><html><body>portal</body></html>',None,'pdf'),
        'zip':(b'PK\x03\x04generic zip bytes',None,'docx'),
        'text':(b'Plain official text\n',None,'unknown'),
    }
    for expected,(content,content_type,extension) in fixtures.items():
        path=tmp_path/f'object.{extension}'
        path.write_bytes(content)
        assert identify_format(path,content_type=content_type).format==expected


def test_format_detection_uses_content_type_and_extension_as_fallback(tmp_path):
    path=tmp_path/'opaque-object';path.write_bytes(b'')
    assert identify_format(path,content_type='application/pdf').source=='content_type'
    assert identify_format(path,original_name='source.docx').format=='docx'
    assert identify_format(path).format=='unknown'
