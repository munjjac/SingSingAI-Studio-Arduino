"""HTTP streaming integration for planned, verified multi-file partial edits."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import secrets
import time

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from .editing import make_plan, make_edit_messages, completion, apply_model_patch, ContextBudgetError
from .codecheck import inspect_code, inspect_request_constraints, compiler_feedback
from .workspace import entrypoint, project_framework, SOURCE_EXTENSIONS
from .request_contract import prepare_request, inspect_contract
from .library_workspace import dht11_libraries, generation_library_context
from .agent_recovery import recover_staged, RecoveryNeedsInput, resume_request, should_stage, module_request
from .staged_jobs import StagedJobStore, context_guard, continuation, matches_conversation


def generate_partial(body, service):
    s = service
    from .idf_codegen import validate_comment_language, inspect_comment_language
    try:
        comment_language = validate_comment_language(body.get("comment_language", "ko"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not s.MODEL.lock.acquire(blocking=False):
        raise HTTPException(409, "다른 코드 생성이 진행 중입니다.")
    try:
        with s.STATE_LOCK:
            project = s.read_project()
            s.ensure_c_project(project)
            entry = entrypoint(project)
            framework = project_framework(project)
            builder = s.builder_for(project)
            s.ensure_revision_history()
            snapshot = s.REVISIONS.capture(s.WORKSPACE,project)
            files = snapshot["files"]
            revision_status = s.REVISIONS.status(s.WORKSPACE,project)
            parent_id = revision_status["current_revision_id"]
            prompt = body.get("prompt",project["prompt"])
            chat_prompt = prompt
            model_selection = body.get("model",project["model"])
            if not isinstance(prompt,str) or not prompt.strip() or len(prompt)>6000:
                raise HTTPException(422,"요청을 1~6000자로 입력하세요.")
            messages=s.read_chat()
            job_store=StagedJobStore(s.CHAT_PATH.parent/'staged-work')
            resume_note=None;resume_job=None
            try:pending_job=job_store.read()
            except ValueError as exc:
                if continuation(prompt):raise HTTPException(409,str(exc)) from exc
                pending_job=None
            prompt, resumed_from = resume_request(prompt, messages)
            if continuation(chat_prompt) and matches_conversation(pending_job,messages):
                # A process interruption may leave no assistant failure receipt.
                if not resumed_from:
                    prompt,resumed_from=resume_request(chat_prompt,[{'role':'assistant','status':'needs_input','request_id':pending_job['request_id'],'recovery':{'request':pending_job['request']}}])
                if (pending_job['guard']==context_guard(snapshot,parent_id,comment_language) and pending_job['request']==prompt
                        and pending_job.get('scope')==body.get('scope')):
                    resume_job=pending_job
                else:
                    resume_note='코드·설정·수정 범위 또는 요청 조건이 바뀌어 현재 프로젝트에서 새 단계 계획을 만듭니다.'
            try:
                requested_assignments, contract = prepare_request(prompt, project["assignments"], framework=framework, board_id=project.get("board"),
                    source="\n".join(text for path,text in files.items() if Path(path).suffix.lower() in SOURCE_EXTENSIONS|{".ino"}))
            except ValueError as exc:
                s.reject_pin_request(prompt, str(exc), parent_id)
            pins = s.validate_assignments(requested_assignments, project.get("board"))
            if not pins["valid"]:
                s.reject_pin_request(prompt, "연결을 확인해 주세요: " + " / ".join(item["message"] for item in pins["errors"]) + " 올바른 GPIO와 장치 이름을 대화로 알려 주세요. 기존 작업은 유지합니다.", parent_id)
            organization = s.organization_for_request(body, files)
            model_id = "프로젝트 정리" if organization else s.resolve_generation_model(model_selection)
            memory = s.project_memory()
            memory.sync_revisions(s.REVISIONS.iter_records())
            history = memory.retrieve(parent_id,prompt)
        index = s.CODE_INDEX.build(files)
        upload_intent = s.capture_generation_upload(body, project)
    except BaseException:
        s.MODEL.lock.release()
        raise
    request_id = secrets.token_hex(12)

    def events():
        start = time.perf_counter()
        recorded = False
        build_locked = False
        result = None
        plan = None
        public_plan = None
        attempts = []
        first_token = None
        committed = None
        upload_result = s.generation_upload(upload_intent, saved=False)
        warnings = []
        recovery_info = None
        job = None
        library_ids = project["library_ids"]
        def emit(value):
            return json.dumps(value,ensure_ascii=False)+"\n"
        def record_best_effort(action, message):
            try:
                action()
            except Exception:
                # A failed receipt/log must never change the workspace outcome.
                warnings.append(message)
        def check_stage(candidate_files):
            from .semantic_checks import inspect_semantics
            semantic = inspect_semantics(files, candidate_files, prompt)
            combined='\n'.join(v for p,v in candidate_files.items() if Path(p).suffix.lower() in SOURCE_EXTENSIONS|{".ino"})
            errors=semantic['errors']+inspect_code(combined,requested_assignments,framework=framework,board_id=project.get("board"))['errors']
            if errors:raise ValueError('\n'.join(e['message'] for e in errors))
            # No stage writes project files, revisions or hardware. Builds use
            # the existing isolated compiler staging area under its lock.
            if not s.BUILD_LOCK.acquire(blocking=False):
                raise RuntimeError("다른 빌드가 진행 중입니다. 완료 후 다시 요청하세요.")
            try:
                s.LATEST_BUILD = None
                sources = {p.removeprefix('main/'):v for p,v in candidate_files.items()
                           if p != entry and Path(p).suffix.lower() in SOURCE_EXTENSIONS}
                from .integration_codegen import link_probe
                probe=link_probe(candidate_files,entry,plan.get('new_files',[]))
                checked = builder.compile(probe,s.LIBRARIES.library_paths(library_ids),source_files=sources)
                from .regression import RegressionRunner
                manifest = json.loads(files['main/regression.json']) if 'main/regression.json' in files else None
                tests = RegressionRunner(s.ROOT,work_root=s.DATA/'regression').run(candidate_files,manifest) if checked['success'] else {'status':'not_run'}
                return {'build':checked,'function_tests':tests}
            finally:
                s.BUILD_LOCK.release()
        def check_final(candidate_files):
            from .semantic_checks import inspect_semantics
            combined='\n'.join(v for p,v in candidate_files.items() if Path(p).suffix.lower() in SOURCE_EXTENSIONS|{".ino"})
            checks=inspect_code(combined,requested_assignments,framework=framework,board_id=project.get("board"))
            errors=checks['errors']+inspect_request_constraints(combined,prompt,framework=framework)+inspect_contract(candidate_files,contract)['errors']
            errors+=inspect_semantics(files,candidate_files,prompt)['errors']
            for path,content in candidate_files.items():
                if path.endswith(('.c','.h')) and content!=files.get(path):
                    errors+=inspect_comment_language(content,comment_language,original_code=files.get(path))
            if errors:raise ValueError('\n'.join(e['message'] for e in errors))
        def save_stage(work, progress):
            job.update(work=work,progress=progress,request_id=request_id)
            job_store.write(job)
        def validate_module_stage(candidate_files,stage):
            # Check a module's GPIO before retaining it. Its later caller cannot
            # repair a locked earlier driver. Scheduling belongs to the caller.
            if not stage['new_files']:return
            focused=module_request(prompt,stage['new_files'])
            if focused==prompt:return
            _,local_contract=prepare_request(focused,[],framework=framework,board_id=project.get('board'))
            local_contract['interval_ms']=None
            combined='\n'.join(v for p,v in candidate_files.items() if Path(p).suffix.lower() in SOURCE_EXTENSIONS|{".ino"})
            errors=inspect_contract({p:v for p,v in candidate_files.items() if p in stage['new_files']},local_contract)['errors']
            if errors:raise ValueError('\n'.join(e['message'] for e in errors))
        try:
            if not resume_job:job_store.clear()
            s.append_chat("user",chat_prompt,request_id,status="submitted",model=model_id,content_type="text",
                          mode="patch",parent_revision_id=parent_id,resumed_from=resumed_from)
            if resumed_from:
                yield emit({'type':'status','message':'추가 설명과 현재 저장된 코드를 기준으로 이전 요청을 이어서 처리합니다.'})
            if resume_note:yield emit({'type':'status','message':resume_note})
            if any(pin["call"] == "DHT" for pin in contract["pins"]):
                yield emit({"type": "status", "message": "DHT11 센서 라이브러리와 의존성을 준비하고 있습니다."})
                library_ids = dht11_libraries(s, library_ids)
            yield emit({"type":"status","message":"프로젝트에서 관련 함수와 이전 작업을 찾고 있습니다.","mode":"patch"})
            if organization:
                load_seconds = 0
                prepared = s.organization.move_module(files, organization)
                plan = {"summary":"기존 함수 본문을 보존하며 기능별 파일로 분리합니다.",
                        "files":[{"path":path,"symbols":[]} for path in prepared["changed_files"]],
                        "block_ids":organization["block_ids"],"planning_metrics":[],"new_files":organization["new_files"]}
            else:
                load_seconds = s.MODEL.ensure(model_id)
                if resume_job:
                    plan=deepcopy(resume_job['plan']);plan['planning_metrics']=[]
                    yield emit({'type':'status','message':f"보관한 단계 계획을 불러왔습니다. 완료된 {resume_job['work']['cursor']}개 단계를 재검사한 뒤 이어갑니다."})
                else:
                    planner = make_plan(s.MODEL,s.CODE_INDEX,index,prompt,body.get("scope"),history,seed=int(body.get("seed",42)),allow_staged=True)
                    while True:
                        try:
                            event = next(planner)
                            # Planner output is an internal selection, not source code.
                            if event.get("stage")!="planning":yield emit(event)
                        except StopIteration as complete:
                            plan=complete.value
                            break
            plan["board"] = project.get("board")
            plan["request_contract"] = {"pins": contract["pins"], "interval_ms": contract["interval_ms"]}
            if contract.get("behavior"):
                plan["expected_io"] = contract["behavior"]
            from .semantic_checks import behavior_contracts
            examples=behavior_contracts(files,prompt)
            if examples:
                plan['request_contract']['scalar_examples']=[{'function':c['function'],'cases':c['cases']} for c in examples]
                plan['request_contract']['branch_order']='Handle the special reset input before returning from the general valid-range subtraction branch.'
            import psutil
            memory_details={**memory.stats(),"project_bytes":sum(len(v.encode()) for v in files.values()),
                            "index_cache_bytes":s.CODE_INDEX.cache_bytes,"index_cache_measurement":"estimated_payload_bytes_not_total_RAM","context_tokens":4096,
                            "ram_process_mib":round(psutil.Process().memory_info().rss/1048576,2),
                            "retrieved_history_records":history["retrieved_records"],
                            "ancestor_requests":history["ancestor_requests"],
                            **{key:history.get(key) for key in ("lineage_truncated","lineage_stop_reason","ancestor_record_limit")}}
            public_plan={key:plan[key] for key in ("summary","files","block_ids")}
            public_plan["memory"]=memory_details
            public_plan["assignment_changes"] = contract["assignment_changes"]
            public_plan["new_files"] = plan.get("new_files", [])
            if organization: public_plan["moved_functions"] = prepared["moved_functions"]
            upfront=framework == "espidf" and not organization and (bool(resume_job) or should_stage(plan))
            public_plan['execution']='staged' if upfront else 'single'
            yield emit({"type":"plan","plan":public_plan})
            library_context=generation_library_context(s.LIBRARIES, prompt, library_ids, contract, max_chars=2500)
            feedback=None
            compact_context=not plan.get("empty_starter")
            attempt_limit=1 if organization or upfront else (3 if body.get("auto_repair",True) is not False else 1)
            adaptive = framework == "espidf" and not organization and not upfront and body.get("auto_repair", True) is not False
            last_failure = ""
            failed_io = ""
            repeated_io_failure = False
            skip_normal = False
            for attempt in range(1,attempt_limit+1+int(adaptive)):
                recovering = upfront or (adaptive and attempt == attempt_limit+1)
                if skip_normal and not recovering: continue
                result = None
                completed = None
                attempt_record = {"attempt":attempt,"metrics":{},"context":{}}
                if not recovering: attempts.append(attempt_record)
                try:
                    if recovering:
                        if job is None:
                            job=deepcopy(resume_job) if resume_job else {'version':1,'status':'active','job_id':request_id,
                                'request_id':request_id,'request':prompt,'guard':context_guard(snapshot,parent_id,comment_language),
                                'scope':body.get('scope'),'language':comment_language,'plan':deepcopy(plan),'work':{}}
                        recovered = recover_staged(s.MODEL,files,plan,prompt,requested_assignments,library_context,
                            check_stage=check_stage,attempts=attempts,start=start,seed=int(body.get("seed",42)),
                            comment_language=comment_language,diagnostic=last_failure,mode='planned' if upfront else 'recovery',
                            checkpoint=resume_job['work'] if resume_job else None,on_checkpoint=save_stage,final_check=check_final,
                            validate_stage=validate_module_stage,
                            max_attempts=2 if body.get('auto_repair',True) is not False else 1,job_id=job['job_id'])
                        while True:
                            try:
                                event=next(recovered)
                                if event.get("type")=="recovery": recovery_info=event["recovery"]
                                if event.get('type')=='token' and first_token is None: first_token=time.perf_counter()-start
                                yield emit(event)
                            except StopIteration as complete:
                                result=complete.value
                                break
                        completed=result.pop("_completed")
                        recovery_info=result["recovery"]
                        if not attempts:attempts.append({'attempt':0,'phase':'resumed_final_validation','metrics':{},'reused':True})
                        attempt_record=attempts[-1]
                    else:
                        if attempt>1:
                            yield emit({"type":"reset","stage":"patch","attempt":attempt,
                                        "message":f"검사 결과를 반영해 선택한 부분을 다시 수정합니다 ({attempt-1}/2)."})
                        if organization:
                            budget = {"prompt_tokens_budgeted":0,"max_output_tokens":0}
                            completed = {"metrics":{"total_seconds":0,"completion_tokens":0,"execution":{"backend":"deterministic_refactor"}},"raw_text":"","truncated":False}
                        else:
                            if attempt>1:
                                plan['edit_strategy']='full' if 'EXACT_EDIT_MISMATCH' in last_failure else 'snippets' if '끝까지 생성' in last_failure else plan.get('edit_strategy')
                            messages,budget=make_edit_messages(s.MODEL,plan,prompt,requested_assignments,library_context,
                                                               feedback=feedback,max_tokens=1536,comment_language=comment_language,
                                                               prefer_compact=compact_context, retry_from_measurements=repeated_io_failure)
                            compact_context = compact_context or budget.get("context_compacted", False)
                            if budget.get("context_compacted"):
                                yield emit({"type":"status","stage":"context","message":"필요한 코드는 유지하고 중복 설명을 정리해 계속 작성합니다."})
                            generated=completion(s.MODEL,messages,max_tokens=1536,stage="patch",seed=int(body.get("seed",42))+attempt-1)
                            while True:
                                try:
                                    event=next(generated)
                                    if first_token is None: first_token=time.perf_counter()-start
                                    yield emit(event)
                                except StopIteration as complete:
                                    completed=complete.value
                                    break
                        attempt_record.update(metrics=completed["metrics"],context=budget)
                        if not organization:
                            # Validate scope, identities and syntax before spending
                            # a comment-only call on a rejected structural patch.
                            preflight=apply_model_patch(files,index,plan,completed,comment_language=comment_language)
                            from .semantic_checks import inspect_semantics
                            early=inspect_semantics(files,preflight['files'],prompt)
                            attempt_record['semantic_preflight']=early
                            if not early['valid']: raise ValueError('\n'.join(e['message'] for e in early['errors']))
                            from .comment_repair import repair_patch_comments
                            repair = repair_patch_comments(s.MODEL, completed, plan, comment_language,
                                metrics=attempt_record.setdefault('comment_repair_metrics', []))
                            while body.get('auto_repair',True) is not False:
                                try:
                                    event = next(repair)
                                    if event.get('type') != 'token': yield emit(event)
                                except StopIteration as done:
                                    completed = done.value
                                    break
                        result=prepared if organization else apply_model_patch(files,index,plan,completed,comment_language=comment_language)
                    result["change_summary"]=s.summarize_candidate(files,result["files"],prompt)
                    combined="\n".join(text for path,text in result["files"].items()
                                       if Path(path).suffix.lower() in SOURCE_EXTENSIONS|{".ino"})
                    validation=inspect_code(combined,requested_assignments,framework=framework,board_id=project.get("board"))
                    validation["errors"].extend(inspect_request_constraints(combined,prompt,framework=framework))
                    requirements = inspect_contract(result['files'], contract)
                    validation["requirements"] = requirements
                    validation["errors"].extend(requirements["errors"])
                    validation["warnings"].extend(pins["warnings"])
                    from .semantic_checks import inspect_semantics
                    validation['semantic'] = inspect_semantics(files, result['files'], prompt)
                    validation['errors'].extend(validation['semantic']['errors'])
                    if result["change_summary"] is not None:
                        result["change_summary"]["requirements"] = requirements
                        result["change_summary"]["assignment_changes"] = contract["assignment_changes"]
                        result["change_summary"]["configuration_edits"] = result["configuration_edits"]
                    if framework == "espidf" and not organization:
                        for path, content in result["files"].items():
                            if Path(path).suffix.lower() in (".c", ".h") and content != files.get(path):
                                validation["errors"].extend(inspect_comment_language(content, comment_language, original_code=files.get(path)))
                    validation["valid"]=not validation["errors"]
                    attempt_record["validation"]=validation
                    if not validation["valid"]:
                        raise ValueError("\n".join(item["message"] for item in validation["errors"]))
                    yield emit({"type":"patch","changed_files":result["changed_files"],"diffs":result["diffs"],
                                "preservation":result["preservation"],"change_summary":result["change_summary"]})
                    yield emit({"type":"status","stage":"compile","message":"변경하지 않은 코드를 확인했습니다. 프로젝트 전체를 컴파일합니다."})
                    if not s.BUILD_LOCK.acquire(blocking=False):
                        raise RuntimeError("다른 빌드가 진행 중입니다. 완료 후 다시 요청하세요.")
                    build_locked=True
                    try:
                        s.LATEST_BUILD=None
                        source_files={path.removeprefix("main/"):text for path,text in result["files"].items()
                                      if path!=entry and Path(path).suffix.lower() in SOURCE_EXTENSIONS}
                        build=builder.compile(result["files"][entry],s.LIBRARIES.library_paths(library_ids),source_files=source_files)
                        attempt_record["build"]=build
                        if not build["success"]:
                            raise ValueError("컴파일 실패:\n"+compiler_feedback("\n".join([build.get("stdout") or "", build.get("stderr") or ""])))
                        if contract.get("behavior"):
                            from .uno_behavior import check_built_behavior, io_repair_prompt
                            yield emit({"type":"status","message":"컴파일된 펌웨어의 요청 동작을 가상 보드에서 검사합니다."})
                            check_built_behavior(build, contract, validation)
                            if not validation["valid"]:
                                raise ValueError(io_repair_prompt(validation) or "\n".join(e["message"] for e in validation["errors"]))
                        yield emit({"type":"status","message":"설정한 기존 기능 테스트를 실행합니다."})
                        from .regression import RegressionRunner
                        manifest_text=files.get("main/regression.json")
                        manifest=json.loads(manifest_text) if manifest_text is not None else None
                        function_tests=RegressionRunner(s.ROOT,work_root=s.DATA/"regression").run(result["files"],manifest)
                        attempt_record["function_tests"]=function_tests
                        if function_tests["status"] not in ("passed","not_configured"):
                            raise ValueError("기존 기능 검사 실패 또는 실행 불가:\n"+json.dumps({"errors":function_tests.get("errors"),"tests":function_tests.get("tests")},ensure_ascii=False)[:1400])
                        if upload_intent["mode"] == "auto":
                            yield emit({"type":"status","stage":"upload","message":"검증한 코드를 저장하고 선택한 보드에 업로드합니다."})
                        with s.STATE_LOCK:
                            current=s.read_project()
                            if s.REVISIONS.status(s.WORKSPACE,current)["workspace_revision"]!=revision_status["workspace_revision"]:
                                raise RuntimeError("생성 중 파일 또는 설정이 변경되어 저장하지 않았습니다. 최신 상태에서 다시 요청하세요.")
                            desired={"files":result["files"],"metadata":deepcopy(snapshot["metadata"])}
                            desired["metadata"]["model"]=model_selection
                            desired["metadata"]["assignments"] = requested_assignments
                            desired["metadata"]["library_ids"] = library_ids
                            s.REVISIONS.validate_snapshot(s.WORKSPACE,desired)
                            saved=s.REVISIONS.create(desired,kind="generation",parent_id=parent_id,user_prompt=prompt,request_id=request_id)
                            try:
                                current,checkpoint=s.REVISIONS.restore(saved["id"],s.WORKSPACE,current,s.PROJECT_PATH,s.save_project,
                                                                      checkpoint_label="부분 수정 전 작업 상태")
                            except BaseException:
                                if s.REVISIONS.state()["current_revision_id"]!=saved["id"]:
                                    s.REVISIONS.discard_unactivated_candidate(saved["id"])
                                raise
                            result["change_summary"]=s.summary_status(result["change_summary"],"applied")
                            if recovery_info: recovery_info['state']='completed'
                            committed={"type":"done","code":result["files"][entry],"saved":True,
                                       "mode":"patch","request_id":request_id,"revision_id":saved["id"],
                                       "version_number":saved["version_number"],"validation":validation,
                                       "build":build,"function_tests":function_tests,"plan":public_plan,"recovery":recovery_info,
                                       **{key:result[key] for key in ("changed_files","diffs","preservation","change_summary")},
                                       "upload":s.upload_outcome(upload_intent,"skipped","post_save_error","코드는 저장되었지만 업로드를 시작하지 못했습니다.")
                                       if upload_intent["mode"]=="auto" else upload_result}
                            if job:record_best_effort(lambda:job_store.finish(job),'완료된 단계 작업의 정리 상태를 기록하지 못했습니다.')
                            s.LATEST_BUILD=s.fingerprint(current)
                            upload_result=s.generation_upload(upload_intent,saved=True,build=build,
                                expected_fingerprint=s.LATEST_BUILD,revision_id=saved["id"],build_lock_held=True,builder=builder)
                            committed["upload"]=upload_result
                        break
                    finally:
                        if build_locked:
                            s.BUILD_LOCK.release()
                            build_locked=False
                except (ValueError, json.JSONDecodeError) as exc:
                    if committed is not None:
                        raise
                    attempt_record["error"]=str(exc)
                    last_failure=str(exc)
                    from .comment_repair import CommentRepairError
                    if isinstance(exc, CommentRepairError):
                        raise RecoveryNeedsInput(exc, {'state':'needs_input','request':prompt,'reason':'comments','steps':[]}) from exc
                    if recovering:
                        # A last-stage/final-build failure must be revisable on
                        # continuation, not an endless replay of the same draft.
                        if job and job.get('work',{}).get('last_base') and job['work']['cursor']==len((recovery_info or {}).get('steps',[])):
                            job['work']=job['work']['last_base']
                            job['work']['failed_step']=job['work']['cursor']
                            job['work']['diagnostic']=str(exc)[-2400:]
                            if recovery_info and recovery_info.get('steps'):
                                recovery_info['steps'][-1]['status']='failed'
                                recovery_info['completed_steps']=job['work']['cursor']
                                job['progress']=deepcopy(recovery_info)
                            record_best_effort(lambda:job_store.write(job),'마지막 단계의 재시작 위치를 보관하지 못했습니다.')
                        if isinstance(exc, RecoveryNeedsInput): raise
                        raise RecoveryNeedsInput(exc, recovery_info or {"request":prompt,"steps":[]}) from exc
                    if not adaptive and attempt==attempt_limit: raise
                    if isinstance(exc,ContextBudgetError) or completed and completed.get("truncated"): skip_normal=True
                    feedback=str(exc)
                    repeated_io_failure = bool(failed_io and feedback == failed_io)
                    if feedback.startswith("FIRMWARE I/O MISMATCH:"):
                        failed_io=feedback
                    elif failed_io:
                        feedback+="\n"+failed_io
                    # Repeating a rejected comment draft makes a small model copy
                    # the same language/terse labels again. Keep code-failure drafts.
                    if plan.get("arduino_starter") and result and result.get("files", {}).get(entry):
                        feedback+="\nPrevious complete sketch:\n"+result["files"][entry]
                    elif "COMMENT_LANGUAGE_MISMATCH" not in feedback:
                        feedback+="\nRejected patch (reference only):\n"+(completed or {}).get("raw_text",(completed or {}).get("code",""))[:1400]
            metrics=dict(completed["metrics"])
            all_metrics=plan["planning_metrics"]+[a["metrics"] for a in attempts]+[m for a in attempts for m in a.get('comment_repair_metrics',[])]
            metrics.update(model=model_id,model_selection=model_selection,
                           model_load_seconds=load_seconds,request_total_seconds=time.perf_counter()-start,
                           first_token_request_seconds=first_token,attempt_count=len(attempts),
                           planning_calls=len(plan["planning_metrics"]),planning_metrics=plan["planning_metrics"],
                           generation_seconds_total=sum(x.get("total_seconds",0) for x in all_metrics),
                           completion_tokens_total=s.reported_token_total(all_metrics),
                           memory=memory_details)
            metadata={"mode":"patch","plan":public_plan,"changed_files":result["changed_files"],"diffs":result["diffs"],
                      "validation":validation,
                      "preservation":result["preservation"],"function_tests":function_tests,"build":build,
                      "change_summary":result["change_summary"],"upload":upload_result}
            if recovery_info: metadata['recovery']=recovery_info
            record_best_effort(lambda:s.append_chat("assistant","선택한 부분의 코드 수정을 완료했습니다.",request_id,status="completed",content_type="patch",
                          model=model_id,saved=True,metrics=metrics,revision_id=saved["id"],version_number=saved["version_number"],
                          revision_scope="workspace",elapsed_seconds=time.perf_counter()-start,**metadata),
                          "코드는 저장되었지만 대화 기록을 남기지 못했습니다.")
            recorded=True
            if organization:
                record_best_effort(lambda:s.mark_organization(organization.get("message_id"),"applied"),"분리는 완료됐지만 제안 표시를 갱신하지 못했습니다.")
            record_best_effort(lambda:s.journal({"event":"partial_generation","request_id":request_id,"metrics":metrics,"attempts":attempts,
                       "preservation":result["report"],"revision_id":saved["id"],"changed_files":result["changed_files"],
                       "change_summary":result["change_summary"],"upload":upload_result,"warnings":list(warnings)}),
                       "코드는 저장되었지만 작업 로그를 남기지 못했습니다.")
            yield emit({"type":"done","code":result["files"][entry],"saved":True,"metrics":metrics,
                        "validation":validation,"attempts":attempts,"pipeline_seconds":metrics["request_total_seconds"],
                        "request_id":request_id,"revision_id":saved["id"],"version_number":saved["version_number"],"warnings":warnings,**metadata})
        except Exception as exc:
            if committed is not None:
                warnings.append("코드는 저장되었지만 완료 상태의 일부를 표시하지 못했습니다. 파일과 버전 기록을 새로고침하세요.")
                record_best_effort(lambda:s.journal({"event":"partial_generation_receipt_error","request_id":request_id,
                                   "revision_id":committed["revision_id"],"message":str(exc),"saved":True}),
                                   "코드는 저장되었지만 작업 로그를 남기지 못했습니다.")
                recorded=True
                yield emit({**committed,"warnings":warnings})
                return
            if plan is None and isinstance(exc,ValueError) and not organization and body.get('auto_repair',True) is not False:
                exc=RecoveryNeedsInput(exc,{'request':prompt,'steps':[],'reason':'planning'})
            needs_input = isinstance(exc, RecoveryNeedsInput)
            if needs_input: recovery_info=exc.recovery
            record_best_effort(lambda:s.journal({"event":"partial_generation_error","request_id":request_id,"message":str(exc),"attempts":attempts,
                                               "recovery":recovery_info,"diagnostic":getattr(exc,'diagnostic',str(exc)),
                                               "model_diagnostic":getattr(exc,"model_diagnostic",None)}),
                               "작업 실패 로그를 남기지 못했습니다.")
            # A failed stream/patch parse has no current candidate. Do not attach
            # the preceding repair attempt's checks as if they verified this one.
            last=attempts[-1] if attempts and result is not None else {}
            failure_details={key:last[key] for key in ("build","function_tests","validation") if key in last}
            if result:
                failure_details.update({key:result[key] for key in ("changed_files","diffs","preservation")})
                failure_details["change_summary"]=s.summary_status(result["change_summary"],"not_applied")
            record_best_effort(lambda:s.append_chat("assistant",str(exc),request_id,status="needs_input" if needs_input else "error",content_type="error",model=model_id,mode="patch",
                          saved=False,plan=public_plan,upload=upload_result,recovery=recovery_info,diagnostic=getattr(exc,'diagnostic',None),elapsed_seconds=time.perf_counter()-start,**failure_details),
                          "작업 실패의 대화 기록을 남기지 못했습니다.")
            recorded=True
            yield emit({"type":"error","message":str(exc),"mode":"patch","saved":False,"needs_input":needs_input,"recovery":recovery_info,
                        "diagnostic":getattr(exc,'diagnostic',None),"upload":upload_result,"warnings":warnings,**failure_details})
        finally:
            if build_locked:
                s.BUILD_LOCK.release()
            try:
                if not recorded and committed is None:
                    pending=bool(job and job.get('work'))
                    record_best_effort(lambda:s.append_chat("assistant","단계별 작업이 중단되었습니다. 보관한 작업은 ‘이어서 진행해줘’로 계속할 수 있습니다." if pending else "",request_id,
                                       status="needs_input" if pending else "cancelled",content_type="status",model=model_id,mode="patch",saved=False,
                                       recovery={**(recovery_info or {}),'state':'needs_input','request':prompt,'checkpoint':True,'job_id':job['job_id']} if pending else None),
                                       "중단 상태의 대화 기록을 남기지 못했습니다.")
            finally:
                s.MODEL.lock.release()
    return StreamingResponse(events(),media_type="application/x-ndjson",headers={"Cache-Control":"no-store"})
