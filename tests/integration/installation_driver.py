import hashlib
import importlib
import json
import sys
import time
import os
import platform
import uuid
from pathlib import Path
import bpy, addon_utils
base=Path(os.environ['NODE_RENDER_INSTALL_TEST_ROOT']).resolve()
assert Path(bpy.utils.user_resource('CONFIG')).resolve()==(base/'config').resolve(), 'Blender preferences are not isolated'
assert addon_utils.enable('flamenco',default_set=True)
module=importlib.import_module('bl_ext.nr_release_gate.node_render')
assert Path(module.__file__).resolve().is_relative_to(base/'repository'), 'Extension repository is not isolated'
ui=importlib.import_module(module.__name__+'.ui')
adapter=importlib.import_module(module.__name__+'.flamenco')
learning=importlib.import_module(module.__name__+'.core.learning')
compat=importlib.import_module(module.__name__+'.compat')
root=base/'shared output'
root.mkdir(exist_ok=True)
prefs=ui._preferences()
assert not prefs.shared_output_root
prefs.shared_output_root=str(root)
bpy.context.preferences.addons['flamenco'].preferences['manager_url']='http://test-manager.invalid:8080'
scene=bpy.context.scene
scene.render.engine='CYCLES'
scene.cycles.samples=800
scene.cycles.use_adaptive_sampling=False
scene.cycles.use_denoising=False
settings=scene.node_render
# Exercise the installed extension's public HTTP contract without a live farm.
import http.server, threading, re
manager_dir=base/'manager component'
manager_dir.mkdir()
(manager_dir/'flamenco-manager').write_bytes(b'isolated installation fixture')
(manager_dir/'scripts').mkdir()
(manager_dir/'scripts/node_render.js').write_text('default:"0.4.1"')
fixture_worker_id=str(uuid.uuid4())
class FixtureManager(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def do_GET(self):
        prefix='/api/v3/worker-mgt/workers'
        if self.path=='/api/v3/jobs/type/node-render':
            script=(manager_dir/'scripts/node_render.js').read_text(encoding='utf-8')
            marker=re.search(r'default:"([0-9.]+)"',script).group(1)
            value={'name':'node-render','settings':[{'key':'runtime_version','default':marker}]}
        elif self.path=='/api/v3/version':
            value={'version':'3.9.3'}
        elif self.path==prefix:
            value={'workers':[{'id':fixture_worker_id}]}
        elif self.path==prefix+'/'+fixture_worker_id:
            value={'id':fixture_worker_id,'name':'Fixture worker','status':'awake',
                   'platform':'linux','supported_task_types':['blender'],'tags':[]}
        elif self.path.startswith('/api/v3/configuration/shared-storage/users/'):
            value={'location':str(root)}
        else:
            self.send_error(404);return
        data=json.dumps(value).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers();self.wfile.write(data)
http_fixture=http.server.ThreadingHTTPServer(('127.0.0.1',0),FixtureManager)
http_thread=threading.Thread(target=http_fixture.serve_forever,daemon=True)
http_thread.start()
try:
    client=adapter.ManagerClient('http://127.0.0.1:'+str(http_fixture.server_port))
    try:client.require_job_type()
    except adapter.IntegrationError:pass
    else:raise AssertionError('Installed extension accepted the old Manager component')
    assert bpy.ops.node_render.install_manager(directory=str(manager_dir))=={'FINISHED'}
    assert client.require_job_type()['settings'][0]['default']==adapter.VERSION
    assert (manager_dir/'scripts/node_render.js').read_bytes()==(Path(module.__file__).parent/'resources/node_render.js').read_bytes()
    assert len(list((manager_dir/'scripts').glob('*.bak')))==1
    discovery=client.discover()
    assert discovery['workers'][0]['id']==fixture_worker_id
    assert discovery['storage']['location']==str(root)
finally:
    http_fixture.shutdown();http_fixture.server_close();http_thread.join(timeout=5)
defaults={'mode':settings.mode,'output_root':settings.output_root,'use_output_override':settings.use_output_override,'advanced':settings.expert,'cooperative_animation':settings.cooperative_animation,'sticky_relearn_present':hasattr(settings,'refresh_learning')}
assert not hasattr(settings,'refresh_learning')
assert not settings.output_root
assert ui._output_path(settings)==root
newscene=bpy.data.scenes.new('Inherited default')
assert ui._output_path(newscene.node_render)==root
newscene.node_render.use_output_override=True
newscene.node_render.output_root=str(base/'other shared')
assert ui._output_path(newscene.node_render)==base/'other shared'
assert ui._output_path(settings)==root
newscene.node_render.output_root='relative/output'
try:ui._output_path(newscene.node_render)
except adapter.IntegrationError:pass
else:raise AssertionError('Relative output accepted')
image=bpy.data.images.new('snapshot-test-asset',width=2,height=2)
image.use_fake_user=True
asset=base/'textures/a.png'
asset.parent.mkdir(exist_ok=True)
image.filepath=str(asset)
image.file_format='PNG'
image.save()
image.filepath='//textures/a.png'
original=base/'artist-project.blend'
bpy.ops.wm.save_as_mainfile(filepath=str(original))
scene.objects['Cube'].location.x=2
project=ui._project_key(scene)
history=root/'.node-render/history'
profile_dir=root/'.node-render/profiles'
profile_dir.mkdir(parents=True,exist_ok=True)
node_ids=[str(uuid.uuid4()),str(uuid.uuid4())]
event_prefix=uuid.uuid4().hex
base_context=compat.scene_context(scene,project)
for i,node_id in enumerate(node_ids):
    node=settings.nodes.add()
    node.worker_id=node_id
    node.name='Fixture computer '+str(i)
    node.status='awake'
    node.can_render=True
    node.selected=True
    profile_key='fixture-profile-'+str(i)
    profile={'backend':'CPU','devices':[{'name':'Fixture CPU','type':'CPU','id':'CPU'}]}
    (profile_dir/(node_id+'.json')).write_text(json.dumps({'node_id':node_id,'profile_key':profile_key,'profile':profile,'observed_at':time.time()}))
    ctx=learning.history_context(base_context,project,node_id,profile_key,0,'cooperative')
    for j,samples in enumerate((200,400,600)):
        seconds=samples*(0.5 if i==0 else 0.125)
        row=dict(ctx,event_id=f'{event_prefix}-ui-{i}-{j}',job_id=f'fixture-{j}',samples=samples,timestamp=time.time(),phase='production',timing_version=2,timing_source='cycles-exr',sampling_seconds=seconds,render_call_seconds=seconds+3,io_seconds=0.2,quantization_seconds=0.01,call_state='cold')
        learning.append_observation(history,row)
ui._update_estimates(scene)
assert all(n.estimate_text.startswith('Estimate ~') for n in settings.nodes),[n.estimate_text for n in settings.nodes]
assert all('Fixture CPU' in n.cached_hardware for n in settings.nodes)
registrations=[{'context':learning.history_context(base_context,project,node.worker_id,'fixture-profile-'+str(i),0,'cooperative'),'verified':True,'node_name':node.name} for i,node in enumerate(settings.nodes)]
plan=learning.decide_plan(learning.load_observations(history),registrations,800)['allocation']
for node,item in zip(settings.nodes,plan):
    assert node.estimate_text==f"Estimate ~{100*item['length']/800:.0f}%"
settings.estimates_stale=False
scene.frame_set(scene.frame_current+1)
assert settings.estimates_stale,'Frame changes did not invalidate estimates'
scene.frame_set(scene.frame_current-1)
settings.estimates_stale=False
scene.camera.location.x+=0.1
bpy.context.view_layer.update()
assert settings.estimates_stale,'Camera changes did not invalidate estimates'
scene.camera.location.x-=0.1
bpy.context.view_layer.update()
settings.nodes[1].selected=False
assert bpy.ops.node_render.reset_performance()=={'FINISHED'}
assert settings.nodes[0].estimate_text=='Learning'
assert learning.read_generations(history,project,node_ids)=={node_ids[0]:1,node_ids[1]:0}
settings.nodes[1].selected=True
identity=adapter.submission_identity('Snapshot test')
scene['node_render_submission']=identity
before=(bpy.data.filepath,bpy.data.is_dirty,image.filepath,bpy.context.preferences.filepaths.save_version,hashlib.sha256(original.read_bytes()).hexdigest())
backup_before=sorted(p.name for p in original.parent.glob('artist-project.blend*'))
adapter._ensure_snapshot_operator(bpy.context)
snapshot=adapter._save_job_snapshot(None,bpy.context)
after=(bpy.data.filepath,bpy.data.is_dirty,image.filepath,bpy.context.preferences.filepaths.save_version,hashlib.sha256(original.read_bytes()).hexdigest())
assert before==after,(before,after)
assert backup_before==sorted(p.name for p in original.parent.glob('artist-project.blend*'))
assert snapshot.is_file() and snapshot!=original
settings.last_submission_token=identity['submission_token']
settings.last_submission_root=str(root)
receipt=root/'.node-render/submissions'
receipt.mkdir(exist_ok=True)
(receipt/(identity['submission_token']+'.json')).write_text(json.dumps(dict(identity,job_id=str(uuid.uuid4()),relative_job_root='Fixture/job',output_relative='frames',report_relative='report.html',status='completed')))
assert ui._refresh_result(scene)
assert settings.actual_output_path==str(root/'Fixture/job/frames')
assert bpy.ops.node_render.result(action='COPY')=={'FINISHED'}
from unittest.mock import patch
terminal_receipt=receipt/(identity['submission_token']+'.json')
published=json.loads(terminal_receipt.read_text(encoding='utf-8'))
published['status']='running'
terminal_receipt.write_text(json.dumps(published),encoding='utf-8')
aborted={'id':published['job_id'],'settings':{'submission_token':identity['submission_token']},
         'status':'failed','activity':'Native process exited during rendering'}
with patch.object(adapter.ManagerClient,'get',return_value=aborted):
    assert bpy.ops.node_render.result(action='REFRESH')=={'FINISHED'}
    assert 'Manager: failed' in settings.result_status and 'Native process exited' in settings.result_status
if not bpy.app.background:
    assert bpy.context.window_manager.clipboard==str(root/'Fixture/job/frames')
bpy.ops.wm.save_userpref()
bpy.ops.wm.open_mainfile(filepath=str(snapshot))
assert Path(bpy.path.abspath(bpy.data.images['snapshot-test-asset'].filepath)).resolve()==asset.resolve()
print('INSTALLED_EXTENSION_SNAPSHOT_UI_PASS',module.__name__)
expected=json.loads((base/'expected-code.json').read_text())
installed=Path(module.__file__).parent
for name,value in expected.items():
    assert hashlib.sha256((installed/name).read_bytes()).hexdigest()==value,name
addon_utils.disable(module.__name__,default_set=False)
assert not hasattr(bpy.types.Scene,'node_render')
assert addon_utils.enable(module.__name__,default_set=True)
assert hasattr(bpy.types.Scene,'node_render')
bpy.ops.wm.save_userpref()
result={'status':'passed','addon_version':[int(value) for value in adapter.VERSION.split('.')],
        'blender_version':list(bpy.app.version),'blender_build':bpy.app.build_hash.decode(),
        'operating_system':platform.system()+' '+platform.machine(),
        'installer':'Blender extension install-file (same package installer as Install from Disk)',
        'package_installed':True,'extension_namespace':module.__name__,
        'manager_component_install_operator':True,'old_component_rejected_before_submit':True,
        'component_refresh_contract':True,'computer_discovery_http_contract':True,
        'manager_http_fixture_only':True,
        'manager_native_exit_overrides_running_receipt':True,
        'enabled_after_install':True,'scene_properties_registered':True,'render_panel_registered':True,
        'defaults':defaults,'official_flamenco_addon_version':list(importlib.import_module('flamenco').bl_info['version']),
        'canonical_estimates':True,'scoped_reset':True,'snapshot_preserved_original':True,
        'relative_assets_preserved':True,'camera_and_frame_invalidation':True,
        'copy_operator_executed':True,'system_clipboard_verified':not bpy.app.background,
        'shared_default_inherited_by_new_scene':True,'project_override_isolated':True,
        'relative_output_rejected':True,'portable_result_receipt':True,'disable_reenable_successful':True,
        'limitations':['Headless operator tests; no screenshot or OS clipboard assertion','Manager HTTP fixture in this installation test']}
(base/'driver-results.json').write_text(json.dumps(result,indent=2))
