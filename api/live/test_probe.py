"""Run from the repository with python -m unittest api.live.test_probe."""
from threading import Thread
import base64
import os
import time
import sys
from pathlib import Path
from unittest import TestCase, mock, skipUnless
import requests
from farnaut_live import probe

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class LiveTests(TestCase):
    def start(self, key=None, region=None, action=None):
        app = probe.server(key, region, action)
        thread = Thread(target=app.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(app.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(app.shutdown)
        return 'http://' + app.host

    def test_openai_contract(self):
        with mock.patch.object(probe.requests, "post") as post:
            post.return_value.status_code = 201
            post.return_value.json.return_value = {"transport": {"sdp": "answer"}}
            self.assertEqual(probe.exchange("offer", "test-only-key"), "answer")
            self.assertEqual(post.call_args.args[0], "https://api.openai.com/v1/live/sessions")
            options = post.call_args.kwargs
            self.assertFalse(options["allow_redirects"])
            self.assertEqual(options["headers"]["Authorization"], "Bearer test-only-key")
            self.assertEqual(options["json"]["session"]["model"], "gpt-live-1.2")
            self.assertEqual(options["json"]["transport"], {"type": "webrtc", "sdp": "offer"})
            post.return_value.status_code = 401
            with self.assertRaisesRegex(ValueError, "OpenAI HTTP 401"):
                probe.exchange("offer", "test-only-key")

    def test_exchange(self):
        base = self.start("test-only-key")
        self.assertNotIn("test-only-key", requests.get(base, timeout=3).text)
        sdp = "v=0\r\nm=audio\r\nm=video\r\na=rtpmap:100 H264/90000"
        headers = {"Origin": base, "Content-Type": "application/sdp"}
        with mock.patch.object(probe, "exchange", return_value="answer") as exchange:
            self.assertEqual(requests.post(base+"/session", data=sdp, timeout=3).status_code, 403)
            self.assertEqual(requests.post(base+"/session", headers=headers, data="bad", timeout=3).status_code, 400)
            self.assertEqual(requests.post(base+"/session", headers=headers, data=sdp, timeout=3).text, "answer")
            exchange.assert_called_once_with(sdp, "test-only-key")

    def test_instant_offer_excludes_task_data(self):
        with mock.patch.object(probe.requests,"post") as post:
            post.return_value.status_code = 201
            post.return_value.json.return_value = {"transport":{"sdp":"v=0 answer"},"expires_at":1234}
            self.assertEqual(probe.ticket("sdp","test-only-key",4),("v=0 answer",1234))
            self.assertEqual(post.call_args.args[0],"https://api.openai.com/v1/live/connections")
            options = post.call_args.kwargs["json"]
            self.assertEqual(options["transport"],dict(type="webrtc",sdp="sdp",dcid=4))
            model = options["session"]["delegation"]["responses"]
            self.assertNotIn("tools",model)
            self.assertEqual(model["tool_choice"],"none")
            self.assertNotIn("test-only-key",str(options))

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_loopback(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base)
            for _ in range(2):
                page.click("#start")
                page.click("#change")
                try:
                    page.wait_for_function("Number(document.querySelector('output').textContent.split(' ')[1]) >= 3", timeout=10000)
                except Exception:
                    self.fail((page.inner_text("output"), errors))
                page.click("#stop")
                self.assertEqual(page.inner_text("output"), "已断开")
            self.assertEqual(errors, [])
            browser.close()

    def test_vault(self):
        with mock.patch.object(probe, "vault") as backend, mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            with mock.patch.object(sys.stdin, "isatty", return_value=True), mock.patch.object(probe, "getpass", return_value="fake"):
                probe.api_key(save=True)
            store = backend.return_value
            store.set_password.assert_called_once_with("Farnaut.Live", "openai", "fake")
            store.get_password.return_value = "fake"
            self.assertEqual(probe.api_key(), "fake")

    def test_region_rejects_wrong_geometry(self):
        client = mock.MagicMock()
        client.request.return_value.__enter__.return_value.headers = {
            "X-Desktop-X":"1", "X-Desktop-Y":"0", "X-Desktop-Width":"200", "X-Desktop-Height":"100"}
        scripts = str(Path(__file__).resolve().parents[2] / "skills/farnaut/scripts")
        with mock.patch.object(sys, "path", [scripts, *sys.path]), self.assertRaisesRegex(ValueError, "region"):
            next(probe.desktop_frames([0,0,200,100], client))

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_region_loopback(self):
        base = self.start(region=[-200,0,200,100])
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            encoded = page.evaluate("""() => {
              const c = document.createElement("canvas");
              c.width=200; c.height=100;
              const ctx=c.getContext('2d');
              ctx.fillStyle='orange'; ctx.fillRect(0,0,200,100);
              return c.toDataURL('image/jpeg').split(',')[1];
            }""")
            def frames(region):
                self.assertEqual(region, [-200,0,200,100])
                for i in range(60):
                    yield base64.b64decode(encoded)
                    time.sleep(.15)
            with mock.patch.object(probe, "desktop_frames", frames):
                self.assertEqual(requests.post(base+"/region", timeout=3).status_code, 403)
                page.click("#start")
                page.wait_for_function("Number(document.querySelector('output').textContent.split(' ')[1]) >= 3", timeout=10000)
                self.assertEqual(page.evaluate("document.querySelector('canvas').width"), 200)
                page.click("#stop")
                self.assertEqual(page.evaluate("document.querySelector('canvas').getContext('2d').getImageData(0,0,1,1).data[3]"), 0)
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_instruction_queue(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            page.evaluate("""async () => {
                const {controller} = await import('/controller.js');
                window.sent = [];
                document.querySelector('#task').hidden = false;
                const s = {abort:new AbortController()};
                const handle = controller(s, {}, (_,e)=>sent.push(e), (_,text)=>({text}), ()=>{});
                window.complete = (id) => {
                    for(const type of ['response.created','response.completed'])
                        handle({delegation_id:id, event:{type, response:{id}}});
                };
            }""")
            page.fill('#request', 'first')
            page.click('#submit')
            page.fill('#request', 'second')
            page.click('#append')
            self.assertEqual(page.locator('#waiting li').count(), 1)
            self.assertEqual(page.evaluate('sent.length'), 2)
            page.evaluate("complete('a')")
            self.assertEqual(page.evaluate('sent[2].text'), 'second')
            page.route("**/cancel", lambda route: route.fulfill(json={"revision":1}))
            page.fill('#request', 'third')
            page.click('#append')
            page.click('#cancel')
            page.wait_for_function("document.querySelector('#log').textContent.includes('已停止')")
            page.evaluate("complete('b')")
            self.assertEqual(page.evaluate('sent.length'), 4)
            self.assertTrue(page.is_enabled('#submit'))
            self.assertEqual(page.locator('#waiting li').count(), 0)
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_native_watch_and_park(self):
        base = self.start(action=mock.Mock(targets={}))
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.add_init_script("""window.managedLive = true; window.liveCondition = true;
                window.outgoing = [];
                const create = RTCPeerConnection.prototype.createDataChannel;
                RTCPeerConnection.prototype.createDataChannel = function (...args) {
                    const channel = window.channel = create.apply(this,args);
                    const send = channel.send.bind(channel);
                    channel.send = data => { outgoing.push(JSON.parse(data)); send(data); };
                    return channel;
                };""")
            page.goto(base)
            page.click("#start")
            page.wait_for_function("window.liveReady()")
            page.evaluate("""() => {
                window.signal = data => channel.onmessage({data: JSON.stringify(data)});
                const emit = event => signal({type:'response.event',delegation_id:'q',event});
                emit({type:'response.created',response:{id:'a'}});
                emit({type:'response.output_text.done',text:'TRIGGER'});
                signal({type:'response.event',delegation_id:'unrelated',
                        event:{type:'response.completed',response:{id:'a'}}});
            }""")
            self.assertIsNone(page.evaluate("liveWatch('waiting')"))
            self.assertEqual(page.evaluate("outgoing.length"), 0)
            page.evaluate("""signal({type:'response.event',delegation_id:'q',
                             event:{type:'response.completed',response:{id:'a'}}})""")
            self.assertIsNone(page.evaluate("liveWatch('waiting')"))
            self.assertEqual(page.evaluate("outgoing.at(-1).type"),"session.update")
            page.evaluate("signal({type:'session.updated',client_event_id:'wrong'})")
            self.assertIsNone(page.evaluate("liveWatch('waiting')"))
            page.evaluate("signal({type:'session.updated',client_event_id:outgoing.at(-1).event_id})")
            self.assertEqual(page.evaluate("liveWatch('waiting')"), "native")
            self.assertEqual(page.evaluate("liveWatchStats()"), {"checks":0, "native":1, "video":None})
            self.assertFalse(page.evaluate("livePark()"))
            page.click("#stop")
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_small_marker_feedback(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            result = page.evaluate("""async () => {
                const {previewSize,changedPixels,localFeedback} = await import('/controller.js');
                const draw = (w,h) => {
                    const c = document.createElement('canvas');
                    c.width=w; c.height=h;
                    const ctx=c.getContext('2d');
                    ctx.fillStyle='silver'; ctx.fillRect(0,0,w,h);
                    return ctx;
                };
                const a=draw(280,280), b=draw(280,280);
                b.fillStyle='red'; b.fillRect(75,43,10,9);
                const pixels = canvas=>{
                    const size=previewSize(canvas.width,canvas.height);
                    const p=draw(...size);
                    p.drawImage(canvas,0,0,...size);
                    return p.getImageData(0,0,...size).data;
                };
                return [previewSize(280,280),previewSize(1280,720),
                        changedPixels(pixels(a.canvas),pixels(b.canvas))>=6,
                        localFeedback(a,b,[140,140],{x:39,y:23}),
                        localFeedback(a,b,[140,140],{x:116,y:115}),
                        localFeedback(a,b,[140,140],{x:-1,y:1})];
            }""")
            self.assertEqual(result, [[192,192],[192,108],True,True,False,None])
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_visual_wait_ignores_stale_frames_and_caret(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            page.evaluate("""async () => {
                const {controller} = await import('/controller.js');
                window.managedLive = true;
                window.sent = [];
                window.calls = [];
                window.s = {armed:true, abort:new AbortController(), lastFrame:1,
                            pixels:new Uint8ClampedArray(64*36*4),snapshotSize:[640,360]};
                window.fetch = async path => {
                    calls.push(path);
                    return Response.json({status:'completed'});
                };
                const handle = controller(s, {}, (_,e)=>sent.push(e), session => {
                    session.viewPixels = session.pixels;
                    return {frame:session.lastFrame};
                }, () => {window.disconnected = true});
                s.begin("Read the new page");
                window.turn = (id,name,args) => {
                    const emit = (type,item) => handle({delegation_id:id,event:{type,item,response:{id}}});
                    emit('response.created');
                    if (name) emit('response.output_item.done', {type:'function_call',name,call_id:id,
                                                                arguments:JSON.stringify(args)});
                    emit('response.completed');
                };
                window.paint = count => {
                    s.lastFrame++;
                    s.pixels = new Uint8ClampedArray(64*36*4);
                    s.pixels.fill(255,0,4*count);
                    s.motionAt = performance.now();
                };
                turn("a","desktop_input",{steps:[{type:"keys",combo:"enter"}]});
            }""")
            page.wait_for_function("sent.length === 3")
            page.evaluate("paint(0); paint(1)")
            page.wait_for_timeout(180)
            self.assertEqual(page.evaluate("sent.length"), 3)
            page.evaluate("paint(100)")
            page.wait_for_function("sent.length === 5")
            self.assertEqual(page.evaluate("sent.at(-2).frame"), 4)
            page.evaluate("turn('b','observe',{})")
            page.wait_for_function("sent.length === 6")
            page.evaluate("paint(100)")
            page.wait_for_timeout(150)
            self.assertEqual(page.evaluate("sent.length"), 6)
            page.evaluate("paint(300)")
            page.wait_for_function("sent.length === 8")
            page.evaluate("turn('c','desktop_input',{steps:[{type:'type',text:'x'}]})")
            page.wait_for_function("sent.length === 9")
            page.evaluate("paint(300)")
            page.wait_for_function("sent.length === 11")
            page.evaluate("turn('d')")
            self.assertEqual(page.evaluate("calls"), ["/input", "/input"])
            self.assertEqual(page.evaluate("s.result.timing.waits.map(w=>w.changed)"), [True, True, False])
            self.assertFalse(page.evaluate("!!window.disconnected"))
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_follow_keeps_one_goal_and_releases_after_final_view(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            page.evaluate("""async () => {
                const {controller} = await import('/controller.js');
                window.managedLive = true;
                window.sent = [];
                window.s = {armed:true, abort:new AbortController(), lastFrame:1};
                const handle = controller(s, {}, (_,e)=>sent.push(e), (session,text) =>
                    ({frame:session.lastFrame,text}), () => {window.disconnected = true});
                window.turn = (id,follow) => {
                    const emit = (type,item) => handle({delegation_id:id,event:{type,item,response:{id}}});
                    emit('response.created');
                    if (follow) emit('response.output_item.done',{type:'function_call',name:'follow',
                        arguments:JSON.stringify(follow),call_id:id});
                    emit('response.completed');
                };
                setInterval(()=>s.lastFrame++,60);
                s.begin("Observe the process");
                turn("a",{seconds:2,interval:1});
            }""")
            page.wait_for_function("sent.length===5")
            page.evaluate("turn('b')")
            self.assertFalse(page.evaluate("!!s.result"))
            page.wait_for_function("sent.length===7")
            page.evaluate("turn('c')")
            page.wait_for_function("sent.length===9")
            page.evaluate("turn('d')")
            times = page.evaluate("s.result.timing.follow.views")
            self.assertLess(times[0],1000)
            self.assertGreaterEqual(times[1],1000)
            self.assertGreaterEqual(times[2],2000)
            self.assertTrue(page.evaluate("s.result.ok && sent[7].frame>sent[5].frame && !window.disconnected"))
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_action_routing_and_read_only_detail_check(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            page.evaluate("""async () => {
                const {controller} = await import('/controller.js');
                window.managedLive = true;
                window.sent = [];
                window.s = {armed:true,abort:new AbortController(),lastFrame:1,
                            snapshotSize:[400,200],pc:{}};
                const handle = controller(s, {}, (_,e)=>sent.push(e), (_,text)=>({text}), ()=>{});
                const jpg=document.createElement('canvas').toDataURL('image/jpeg').split(',')[1];
                window.fetch = async path => {
                    if (path==='/detail') return Response.json({status:'completed',rect:[0,0,100,100],jpeg:jpg});
                    if (path==='/replay') return Response.json({status:'completed',frames:[{agoMs:900,jpeg:jpg}]});
                    throw Error(path);
                };
                window.turn = (id,name,args) => {
                    const emit = (type,item) => handle({delegation_id:id,event:{type,item,
                        response:{id,usage:{input_tokens:50,output_tokens:8}}}});
                    emit('response.created');
                    handle({delegation_id:id,event:{type:'response.output_item.done',response_id:'old',
                        item:{type:'function_call',name:'unexpected',arguments:'{}',call_id:'stale'}}});
                    if (name) emit('response.output_item.done',{type:'function_call',name,
                        arguments:JSON.stringify(args),call_id:id});
                    emit('response.completed');
                };
                setInterval(()=>s.lastFrame++,50);
                s.begin('React to the event',{interactive:true,precise:true});
                turn('a','follow',{seconds:1,interval:5,mode:'review'});
            }""")
            page.wait_for_function("sent.length===5", timeout=4000)
            self.assertEqual(page.evaluate("s.timing.follow.mode"),"act")
            page.evaluate("turn('b')")
            page.wait_for_function("sent.length===7", timeout=4000)
            page.evaluate("turn('c','replay',{seconds:3})")
            page.wait_for_function("sent.length===11", timeout=4000)
            self.assertIn("Historical",page.evaluate("sent[8].item.content[0].text"))
            self.assertIn("latest",page.evaluate("sent[9].text"))
            page.evaluate("turn('d')")
            page.wait_for_function("sent.length===13", timeout=4000)
            self.assertTrue(page.evaluate("s.timing.detailCheck && !s.result"))
            page.evaluate("turn('e','detail',{x:80,y:40})")
            page.wait_for_function("sent.length===16", timeout=4000)
            page.evaluate("turn('f')")
            self.assertTrue(page.evaluate("s.result.ok"))
            self.assertEqual(page.evaluate("s.snapshotSize"),[400,200])
            self.assertEqual(page.evaluate("s.timing.backendTokens"),dict(responses=6,input=300,output=48))
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_review_sends_samples_without_extra_inference(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            page.evaluate("""async () => {
                const {controller} = await import('/controller.js');
                window.managedLive = true;
                window.sent = [];
                window.s = {armed:true, abort:new AbortController(), lastFrame:1};
                const handle = controller(s, {}, (_,e)=>sent.push(e), (session,text) =>
                    ({frame:session.lastFrame,text}), () => {window.disconnected = true});
                const emit = (type,item) => handle({delegation_id:'a',event:{type,item,response:{id:'a'}}});
                setInterval(()=>s.lastFrame++,45);
                s.begin("Review the activity");
                emit('response.created');
                emit('response.output_item.done',{type:'function_call',name:'follow',
                    arguments:JSON.stringify({seconds:2,interval:1,mode:'review'}),call_id:'r'});
                emit('response.completed');
            }""")
            page.wait_for_function("sent.length >= 6", timeout=5000)
            self.assertEqual(page.evaluate("sent.filter(e=>e.type==='response.create').length"),2)
            self.assertTrue(page.evaluate("sent[3].frame < sent[4].frame && !window.disconnected"))
            self.assertIn("Interval ended",page.evaluate("sent[4].text"))
            self.assertEqual(page.evaluate("s.timing.follow.views.length"),2)
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_window_calls_and_recovery_limit(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            page.evaluate("""async () => {
                const {controller,normalizeWindow} = await import('/controller.js');
                window.convert = (name,args) => {
                    const c = normalizeWindow({name,call_id:'1',arguments:JSON.stringify(args)});
                    return c && JSON.parse(c.arguments);
                };
                window.managedLive = true;
                window.sent = [];
                window.calls = [];
                window.s = {armed:true, abort:new AbortController(), lastFrame:1};
                window.fetch = async (path,opts) => {
                    calls.push([path,JSON.parse(opts.body)]);
                    return Response.json({status:'rejected',reason:'focus_mismatch'});
                };
                const handle = controller(s, {}, (_,e)=>sent.push(e), () => ({}), () => {});
                window.turn = id => {
                    const emit = (type,item) => handle({delegation_id:id,event:{type,item,response:{id}}});
                    emit('response.created');
                    emit('response.output_item.done',{type:'function_call',name:'focus',
                        arguments:JSON.stringify({id:2}),call_id:id});
                    emit('response.completed');
                };
                setInterval(()=>s.lastFrame++,40);
                s.begin("Switch windows");
            }""")
            self.assertEqual(page.evaluate("convert('windows',{})"),dict(operation="list",id=0))
            self.assertEqual(page.evaluate("convert('layout',{})"),dict(operation="layout",id=0))
            self.assertEqual(page.evaluate("convert('arrange',{id:2,position:'left'})"),dict(operation="left",id=2))
            self.assertIsNone(page.evaluate("convert('arrange',{id:2,position:'focus'})"))
            self.assertIsNone(page.evaluate("convert('focus',{id:2,extra:1})"))
            for index in range(3):
                page.evaluate("turn",str(index))
                page.wait_for_function(f"sent.length >= {5+index*3}" if index<2 else "!!s.result", timeout=3000)
            self.assertFalse(page.evaluate("s.result.ok"))
            self.assertEqual(page.evaluate("calls[0]"),["/window",dict(operation="focus",id=2,call_id="0")])
            self.assertEqual(page.evaluate("s.timing.tools.map(t=>t.name)"),["focus"]*3)
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_early_tool_dispatch(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            page.evaluate("""async () => {
                const {controller} = await import('/controller.js');
                window.managedLive = true;
                window.sent = [];
                window.calls = [];
                const s = window.session = {armed:true, abort:new AbortController(), lastFrame:1};
                window.fetch = async path => {
                    calls.push(path);
                    return Response.json({status:'completed'});
                };
                const handle = controller(s, {}, (_,event)=>sent.push(event), () => ({frame:1}),
                                          ()=>{ window.disconnected = true; });
                s.begin("goal");
                window.emit = (type, item) => handle({delegation_id:"test",event:{type,item,response:{id:"r"}}});
                emit("response.created");
                const item = {type:"function_call",name:"shell",arguments:'{"name":"date"}',call_id:"a"};
                emit("response.function_call_arguments.done",item);
                if (calls.length) throw Error("premature dispatch");
                emit("response.output_item.done", item);
                emit("response.output_item.done", item);
            }""")
            page.wait_for_function("sent.length === 4")
            self.assertEqual(page.evaluate('calls'), ["/shell"])
            self.assertEqual(page.evaluate('sent[3].type'), "response.create")
            page.evaluate('emit("response.completed")')
            self.assertEqual(page.evaluate('sent.length'), 4)
            self.assertFalse(page.evaluate("!!session.result"))
            browser.close()

    @skipUnless(sync_playwright, "requires Playwright Chromium")
    def test_async_context_and_exclusive_desktop(self):
        base = self.start()
        with sync_playwright() as automation:
            browser = automation.chromium.launch()
            page = browser.new_page()
            page.goto(base)
            page.evaluate("""async () => {
                const {controller} = await import('/controller.js');
                window.sent = [];
                window.calls = [];
                window.s = {abort:new AbortController(), lastFrame:1};
                window.fetch = async (path, options) => {
                    calls.push(path);
                    const {kind,call_id} = JSON.parse(options.body);
                    if (path === '/assist') return Response.json({status:'submitted',agent:{
                        id:call_id,kind,state:'waiting',desktopOwner:kind === 'desktop'?'agent':'live'}});
                    return Response.json({status:'completed'});
                };
                const handle = controller(s, {}, (_,event)=>sent.push(event),
                    session=>({frame:session.lastFrame}), ()=>{});
                window.turn = (id,name,args) => {
                    const emit = (type,item) => handle({delegation_id:id,event:{type,item,response:{id}}});
                    emit('response.created');
                    if(name) emit('response.output_item.done', {type:'function_call',name,call_id:id,
                                                              arguments:JSON.stringify(args)});
                    emit('response.completed');
                };
                window.feedback = (id,state) => s.agentFeedback({id,state,desktopOwner:'live'});
                turn('a','ask_agent',{kind:'work',question:'lookup'});
            }""")
            page.wait_for_function("sent.length === 2")
            self.assertEqual(page.evaluate("JSON.parse(sent[0].item.output).status"), "submitted")
            page.evaluate("feedback('wrong','answered'); feedback('a','thinking'); feedback('a','thinking')")
            self.assertEqual(page.evaluate("sent.length"), 3)
            page.evaluate("turn('b','shell',{name:'build'})")
            page.wait_for_function("sent.length === 5")
            self.assertEqual(page.evaluate("calls"), ["/assist", "/shell"])
            page.evaluate("turn('c'); feedback('a','executing')")
            self.assertFalse(page.evaluate("!!s.result"))
            page.evaluate("feedback('a','answered'); feedback('a','answered'); s.lastFrame = 2")
            page.wait_for_function("sent.length === 9")
            self.assertEqual(page.evaluate("sent.slice(-2)"), [{"frame":2}, {"type":"response.create"}])
            page.evaluate("turn('d','ask_agent',{kind:'desktop',question:'open'})")
            page.wait_for_function("sent.length === 11")
            page.evaluate("turn('e','shell',{name:'build'})")
            page.wait_for_function("sent.length === 12")
            self.assertEqual(page.evaluate("JSON.parse(sent.at(-1).item.output).status"), "deferred")
            self.assertEqual(page.evaluate("calls"), ["/assist", "/shell", "/assist"])
            page.evaluate("feedback('d','declined'); s.lastFrame = 3")
            page.wait_for_function("sent.length === 15")
            page.evaluate("turn('f')")
            self.assertTrue(page.evaluate("s.result.ok"))
            browser.close()
