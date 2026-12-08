from types import SimpleNamespace

from public_grants.documents.docling import DoclingProcessor
from test_corpus_pipeline import Processor, build


class FakeInputFormat:
    PDF='pdf'
    DOCX='docx'


class FakePdfOptions:
    def __init__(self):
        self.do_ocr=True
        self.accelerator_options=SimpleNamespace(device='auto')


class FakePdfFormatOption:
    def __init__(self,*,pipeline_options):self.pipeline_options=pipeline_options


class FakeWordFormatOption:
    pass


class FakePipeline:
    def __init__(self):self.closed=False
    def close(self):self.closed=True


class FakeDocument:
    def export_to_dict(self):return {'text':'synthetic'}
    def export_to_markdown(self):return 'synthetic'


def test_docling_converter_is_initialized_once_reused_and_closed(tmp_path):
    pipe,engine=build(tmp_path);config=pipe.config
    created=[];converted=[];events=[];pipeline=FakePipeline()

    class FakeConverter:
        def __init__(self,**kwargs):
            created.append(kwargs)
            self.initialized_pipelines={'pdf':pipeline}
        def convert(self,path):
            converted.append(path)
            return SimpleNamespace(document=FakeDocument())

    processor=DoclingProcessor(config,progress=events.append,
        bindings_factory=lambda:(FakeInputFormat,FakePdfOptions,FakeConverter,FakePdfFormatOption,FakeWordFormatOption),
        device_resolver=lambda requested:'cuda:0')
    processor.validate()
    assert processor.process(tmp_path/'one.pdf')['markdown']=='synthetic'
    assert processor.process(tmp_path/'two.pdf')['markdown']=='synthetic'
    assert len(created)==1 and len(converted)==2
    assert created[0]['format_options'][FakeInputFormat.PDF].pipeline_options.do_ocr is False
    assert [event['status'] for event in events].count('docling_initialization_started')==1
    initialized=[event for event in events if event['status']=='docling_initialized']
    assert len(initialized)==1 and initialized[0]['effective_device']=='cuda:0'
    processor.close()
    assert pipeline.closed and not processor._converter
    engine.dispose()


def test_processing_stage_closes_injected_processor(tmp_path):
    pipe,engine=build(tmp_path);pipe.acquire(source='bdns')

    class ClosableProcessor(Processor):
        def __init__(self):self.closed=0
        def close(self):self.closed+=1

    processor=ClosableProcessor();pipe.processor=processor
    pipe.process()
    assert processor.closed==1
    engine.dispose()
