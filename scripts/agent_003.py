#!/usr/bin/env python3
"""CLI local para investigación, verificación y evaluación de elegibilidad AGENT-003."""
from __future__ import annotations
import argparse,json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
from public_grants.agent002.persistence import EvaluationStore
from public_grants.agent002.service import evaluate_call
from public_grants.agent003.service import assess_eligibility,verify_evaluation,investigate_followup
from public_grants.agent003.persistence import Agent003Store
from public_grants.agent003.exports import export_assessment

def parser():
 p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
 research=sub.add_parser('research');research.add_argument('--call-id',required=True);research.add_argument('--source');research.add_argument('--objective',required=True);research.add_argument('--model',default='qwen');research.add_argument('--max-iterations',type=int,default=12);research.add_argument('--evaluation-id')
 verify=sub.add_parser('verify');verify.add_argument('--evaluation-id',required=True);verify.add_argument('--model',default='luna')
 followup=sub.add_parser('followup');followup.add_argument('--evaluation-id',required=True);followup.add_argument('--question',required=True);followup.add_argument('--model',default='qwen');followup.add_argument('--max-iterations',type=int,default=12)
 assess=sub.add_parser('assess');assess.add_argument('--evaluation-id',required=True);assess.add_argument('--call-id',required=True);assess.add_argument('--source');assess.add_argument('--profile',required=True);assess.add_argument('--model',default='qwen');assess.add_argument('--verifier-model',default='luna')
 workflow=sub.add_parser('workflow');workflow.add_argument('--call-id',required=True);workflow.add_argument('--source');workflow.add_argument('--objective',required=True);workflow.add_argument('--profile',required=True);workflow.add_argument('--evaluator-model',default='qwen');workflow.add_argument('--verifier-model',default='luna');workflow.add_argument('--assessment-model',default='qwen');workflow.add_argument('--max-iterations',type=int,default=12)
 resume=sub.add_parser('resume');resume.add_argument('--evaluation-id',required=True);resume.add_argument('--max-iterations',type=int)
 status=sub.add_parser('status')
 export=sub.add_parser('export');export.add_argument('--assessment-id',required=True);export.add_argument('--output-zip')
 for cmd in (research,verify,assess,workflow,resume,status,export):
  cmd.add_argument('--corpus',default=os.getenv('PUBLIC_GRANTS_CORPUS',str(ROOT/'corpus_exp001')))
  cmd.add_argument('--agent002-output',default=os.getenv('AGENT002_OUTPUT',str(ROOT/'reports/agent-002')))
  cmd.add_argument('--output',default=os.getenv('AGENT003_OUTPUT',str(ROOT/'reports/agent-003')))
 return p

def _profile(path,call_id=None):
 data=json.loads(Path(path).read_text(encoding='utf-8'))
 if isinstance(data,list):
  matches=[x for x in data if x.get('intended_call_id')==str(call_id)]
  if len(matches)!=1:raise ValueError(f'No hay un único perfil para la convocatoria {call_id}.')
  data=matches[0].get('applicant_profile')
 if not isinstance(data,dict):raise ValueError('El perfil debe ser un objeto JSON.')
 return data
def main(argv=None):
 a=parser().parse_args(argv)
 if a.command=='research':
  r=evaluate_call(a.call_id,a.objective,source=a.source,model=a.model,max_iterations=a.max_iterations,evaluation_id=a.evaluation_id,corpus=a.corpus,output=a.agent002_output)
  print(f"Investigación {r['evaluation_id']} · {r['status']}");return 0 if r['status']=='completed' else 1
 if a.command=='resume':
  from public_grants.agent002.service import resume_evaluation
  r=resume_evaluation(a.evaluation_id,max_iterations=a.max_iterations,corpus=a.corpus,output=a.agent002_output)
  print(f"Investigación {r['evaluation_id']} · {r['status']}");return 0 if r['status']=='completed' else 1
 if a.command=='verify':
  r=verify_evaluation(a.evaluation_id,model=a.model,agent002_output=a.agent002_output,output=a.output,corpus=a.corpus)
  return 0 if r['status']=='completed' else 1
 if a.command=='followup':
  r=investigate_followup(a.evaluation_id,a.question,model=a.model,max_iterations=a.max_iterations,
      agent002_output=a.agent002_output,output=a.output,corpus=a.corpus)
  print(f"Ronda adicional {r.get('evaluation_id')} · {r.get('status')}")
  return 0 if r.get('status')=='completed' else 1
 if a.command in {'assess','workflow'}:
  if a.command=='workflow':
   r=evaluate_call(a.call_id,a.objective,source=a.source,model=a.evaluator_model,max_iterations=a.max_iterations,corpus=a.corpus,output=a.agent002_output,scope='eligibility')
   if r.get('status')!='completed':print(f"Investigación incompleta: {r.get('status')}");return 1
   evaluation_id=r['evaluation_id'];assessment_model=a.assessment_model;verifier_model=a.verifier_model
  else:evaluation_id=a.evaluation_id;assessment_model=a.model;verifier_model=a.verifier_model
  r=assess_eligibility(a.call_id,_profile(a.profile,a.call_id),source=getattr(a,'source',None),evaluation_id=evaluation_id,
      assessment_model=assessment_model,verifier_model=verifier_model,agent002_output=a.agent002_output,output=a.output,corpus=a.corpus)
  print(f"Evaluación {r['assessment_id']} · elegibilidad={r['conclusion']['status']}")
  return 0 if r['conclusion']['status'] in {'eligible','not_eligible','indeterminate'} else 1
 if a.command=='status':
  for item in EvaluationStore(a.agent002_output).list():print(f"investigación {item['evaluation_id']} · {item.get('status')} · {item.get('call',{}).get('identifier')}")
  agent3=Agent003Store(a.output)
  for item in agent3.list_verifications():print(f"verificación {item['evaluation_id']} · {len(item.get('items',[]))} requisitos · {sum(x.get('technical_status')=='error' for x in item.get('items',[]))} errores")
  for item in agent3.list_followups():print(f"ampliación {item['evaluation_id']} · {item.get('status')} · {item.get('question')}")
  for item in agent3.list_assessments():print(f"elegibilidad {item['assessment_id']} · {item.get('conclusion',{}).get('status','en curso')} · {item.get('call',{}).get('identifier')}")
  return 0
 if a.command=='export':
  path=export_assessment(a.assessment_id,output=a.output,agent002_output=a.agent002_output,destination=a.output_zip)
  print(path);return 0
 return 2
if __name__=='__main__':raise SystemExit(main())
