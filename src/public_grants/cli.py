"""CLI operativa para inicializar, adquirir y comprobar el corpus común."""
from __future__ import annotations

import argparse
import json

from .application import ApplicationService


def main(argv=None):
    parser=argparse.ArgumentParser(prog='public-grants')
    commands=parser.add_subparsers(dest='command',required=True)
    for name in ('init','acquire','sync','status','check'):
        command=commands.add_parser(name)
        command.add_argument('--config',default='config/application.yaml')
        command.add_argument('--corpus-manifest',default='config/corpus.yaml')
        command.add_argument('--source',choices=('bdns','sedia'))
        command.add_argument('--id')
        if name in {'acquire','sync'}:command.add_argument('--dry-run',action='store_true')
        if name=='sync':command.add_argument('--stage',action='append',choices=('process','chunk','lexical','embed','classify','grant-index'))
    args=parser.parse_args(argv)
    app=ApplicationService.open(args.config,args.corpus_manifest,initialize=True)
    try:
        if args.command=='init':result={'database':str(app.config.database),'storage':str(app.config.storage),'initialized':True}
        elif args.command=='acquire':result=app.acquire(source=args.source,identifier=args.id,dry_run=args.dry_run)
        elif args.command=='sync':result=app.sync(source=args.source,identifier=args.id,stages=args.stage,dry_run=args.dry_run)
        elif args.command=='status':result=app.pipeline.status(source=args.source,identifier=args.id)
        else:result=app.check()
        print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
        return 0
    finally:app.close()


if __name__=='__main__':
    raise SystemExit(main())
