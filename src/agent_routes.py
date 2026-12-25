"""Flask Blueprint for the Agent page; shares the login session and CSRF protection of the site."""
import os
from flask import Blueprint,current_app,redirect,render_template,request,session,url_for
import llm_client
from agent_runtime import next_state, run_agent
from agent_memory import (MemoryError, get_preferences, validated_memory,
                          handle_explicit_memory_command)

agent_bp=Blueprint('subwise_agent',__name__)

@agent_bp.route('/agent',methods=['GET','POST'])
def agent_page():
    if 'user_id' not in session:return redirect(url_for('login'))
    result=None
    db_path=os.path.join(current_app.instance_path,'subscriptions.db')
    user_id=int(session['user_id'])
    if request.method=='POST':
        question=request.form.get('question','')
        try:
            result=handle_explicit_memory_command(question,db_path,user_id)
            if result is not None:
                session.pop('subwise_pending_question',None)
                session.pop('subwise_last_plan',None)
            else:
                pending=session.pop('subwise_pending_question',None)
                last_plan=session.pop('subwise_last_plan',None)
                result=run_agent(question,db_path,user_id,previous_question=pending,
                                 memory_preferences=validated_memory(db_path,user_id),last_plan=last_plan)
                pending,last_plan=next_state(question,pending,last_plan,result)
                if pending: session['subwise_pending_question']=pending
                # The session is a 4 KB cookie, so an unusually long service list is not carried over.
                if last_plan and len(str(last_plan))<1000: session['subwise_last_plan']=last_plan
        except MemoryError as exc:
            result={'ok':False,'answer':str(exc),'needs_clarification':False,
                    'trace':[{'step':1,'stage':'Memory Error','detail':str(exc)}]}
    try:
        prefs=get_preferences(db_path,user_id)
    except MemoryError:
        prefs=None
    return render_template('agent.html',result=result,preferences=prefs,llm=llm_client.status())
