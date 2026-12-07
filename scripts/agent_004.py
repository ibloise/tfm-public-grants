#!/usr/bin/env python3
"""Cliente de terminal para el orquestador conversacional AGENT-004."""
from __future__ import annotations
import argparse,json,os,sys,zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
from public_grants.agent004.service import chat,conversation,conversations,DEFAULT_OUTPUT
from public_grants.agent004.persistence import ConversationStore

def parser():
 p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
 c=sub.add_parser('chat');c.add_argument('--model',default='qwen');c.add_argument('--conversation-id');c.add_argument('--max-iterations',type=int,default=10)
 view=sub.add_parser('profile');view.add_argument('--conversation-id',required=True)
 ls=sub.add_parser('list')
 exp=sub.add_parser('export');exp.add_argument('--conversation-id',required=True);exp.add_argument('--output-zip')
 for cmd in (c,view,ls,exp):
  cmd.add_argument('--corpus',default=os.getenv('PUBLIC_GRANTS_CORPUS',str(ROOT/'corpus_exp001')))
  cmd.add_argument('--output',default=os.getenv('AGENT004_OUTPUT',str(DEFAULT_OUTPUT)))
  cmd.add_argument('--agent002-output',default=os.getenv('AGENT002_OUTPUT',str(ROOT/'reports/agent-002')))
  cmd.add_argument('--agent003-output',default=os.getenv('AGENT003_OUTPUT',str(ROOT/'reports/agent-003')))
 return p

def _show(row):
 print(f"\n{row['answer']}\n")
 if row.get('references'):
  print('Referencias:')
  for ref in row['references']:print(f"  {ref['result_id']} · {ref['kind']} · {', '.join(ref.get('evidence_ids',[])) or 'ficha/resultado'}")
 if row.get('pending_questions'):
  print('Pendiente:')
  for q in row['pending_questions']:print(f'  - {q}')
 print(f"Conversación: {row['conversation_id']} · {row['status']}")

def _export(conversation_id,output,destination):
 store=ConversationStore(output);data=store.load(conversation_id)
 folder=store.path(conversation_id);destination=Path(destination or folder/'AGENT-004-review.zip')
 destination.parent.mkdir(parents=True,exist_ok=True)
 refs=[{'result_id':x['result_id'],'kind':x['kind'],'summary':x['summary'],
     'profile_version':x.get('profile_version')} for x in data.get('results',[])]
 lines=['# Informe de conversación AGENT-004','',f"Conversación: {conversation_id}",
     f"Perfil, versión {data.get('profile',{}).get('version',0)}",'','## Datos de perfil','']
 for field,item in data.get('profile',{}).get('facts',{}).items():
  lines.append(f"- **{field}:** {item.get('value') if item.get('certainty')!='unknown' else 'Desconocido'} ({item.get('certainty')})")
 lines += ['', '## Conversación','']
 for msg in data.get('messages',[]):lines += [f"**{msg['role']}**: {msg['content']}",'']
 lines += ['## Resultados referenciados','']
 for ref in refs:lines.append(f"- `{ref['result_id']}` · {ref['kind']} · {ref['summary']} · perfil v{ref.get('profile_version')}")
 report=folder/'REPORT.md';report.write_text('\n'.join(lines)+'\n',encoding='utf-8')
 snapshot=folder/'conversation-export.json';snapshot.write_text(json.dumps({'conversation_id':conversation_id,
     'messages':data.get('messages',[]),'profile':data.get('profile'),'results':refs,
     'pending_questions':data.get('pending_questions',[])},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
 tmp=destination.with_suffix(destination.suffix+'.tmp')
 with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:z.write(report,'REPORT.md');z.write(snapshot,'conversation.json')
 tmp.replace(destination);return destination

def main(argv=None):
 a=parser().parse_args(argv)
 if a.command=='chat':
  conversation_id=a.conversation_id
  print('Chat AGENT-004. Ctrl+C para terminar.')
  try:
   while True:
    message=input('Tú> ').strip()
    if not message:continue
    result=chat(message,conversation_id=conversation_id,orchestrator_model=a.model,
        max_iterations=a.max_iterations,corpus=a.corpus,output=a.output,
        agent002_output=a.agent002_output,agent003_output=a.agent003_output,
        on_event=lambda event:print(f"[{event['event']}] {event['status']}",file=sys.stderr))
    conversation_id=result['conversation_id'];_show(result)
  except (EOFError,KeyboardInterrupt):
   print('\nConversación guardada'+(f': {conversation_id}' if conversation_id else ''),file=sys.stderr);return 0
 if a.command=='profile':
  data=conversation(a.conversation_id,output=a.output)
  print(json.dumps(data['profile'],ensure_ascii=False,indent=2));return 0
 if a.command=='list':
  for row in conversations(output=a.output):print(f"{row['conversation_id']} · {row.get('updated_at')} · perfil v{row.get('profile',{}).get('version',0)} · {row.get('turn_status')}")
  return 0
 if a.command=='export':
  print(_export(a.conversation_id,a.output,a.output_zip));return 0
 return 2
if __name__=='__main__':raise SystemExit(main())
