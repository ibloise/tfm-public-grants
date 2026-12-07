"""Comandos de inicialización de la aplicación."""
import argparse
from .config import ApplicationConfig, CorpusManifest
from .database import initialize_application

def main(argv=None):
    parser=argparse.ArgumentParser(prog='public-grants-init')
    parser.add_argument('--config',default='config/application.yaml')
    parser.add_argument('--corpus-manifest',default='config/corpus.yaml')
    args=parser.parse_args(argv)
    config=ApplicationConfig.load(args.config); CorpusManifest.load(args.corpus_manifest)
    path=initialize_application(config.database,config.storage)
    print(f'Base operativa inicializada: {path}')
    return 0
