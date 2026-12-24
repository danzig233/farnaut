// Compare tiny previews, never encoded JPEG bytes. A blinking caret shouldn't wake a wait.
export function changedPixels(a,b) {
  if (!a || !b || a.length !== b.length) return 0;
  let count = 0;
  for (let i=0;i<a.length;i+=4)
    if (Math.abs(a[i]-b[i])+Math.abs(a[i+1]-b[i+1])+Math.abs(a[i+2]-b[i+2]) > 80) count++;
  return count;
}

export function previewSize(w,h) {
  const scale = Math.min(1,192/Math.max(w,h));
  return [Math.max(1,Math.round(w*scale)),Math.max(1,Math.round(h*scale))];
}

// Use the last delivered snapshot as the reference even if input is still in flight.
export function localFeedback(reference, current, size, point) {
  if (!point || !size || !reference || !current ||
      !Number.isInteger(point.x) || !Number.isInteger(point.y)) return null;
  const {width:w,height:h} = current.canvas;
  if (reference.canvas.width !== w || reference.canvas.height !== h) return null;
  const x = Math.floor((point.x+.5)*w/size[0]), y = Math.floor((point.y+.5)*h/size[1]);
  if (x < 0 || y < 0 || x >= w || y >= h) return null;
  const bounds = [Math.max(0,x-32), Math.max(0,y-32),
                  Math.min(w,x+32)-Math.max(0,x-32), Math.min(h,y+32)-Math.max(0,y-32)];
  return changedPixels(reference.getImageData(...bounds).data,current.getImageData(...bounds).data) >= 16;
}

// Translate the model's narrow schemas to the existing SDK endpoint. The host
// still validates every grant, window ID and operation independently.
export function normalizeWindow(call) {
  const name = call.name;
  if (!['windows','focus','layout','arrange'].includes(name)) return call;
  let args;
  try { args = JSON.parse(call.arguments); } catch { return null; }
  if (!args || typeof args !== 'object' || Array.isArray(args)) return null;
  const fields = name === 'arrange' ? ['id','position'] : name === 'focus' ? ['id'] : [];
  if (Object.keys(args).length !== fields.length || fields.some(k => !Object.hasOwn(args,k))) return null;
  if (name === 'arrange' && !['left','right','fill'].includes(args.position)) return null;
  const operation = name === 'windows' ? 'list' : name === 'arrange' ? args.position : name;
  const id = fields.length ? args.id : 0;
  return {...call, name:'window', publicName:name, arguments:JSON.stringify({operation,id})};
}

// A typed request can produce several Responses turns. Keep the next request
// local until all tool results have been returned and the final turn completes.
export function controller(session, targets, send, snapshot, disconnect) {
  const $ = id => document.getElementById(id);
  const submit = $('submit'), log = $('log'), cancel = $('cancel');
  const pending = new Map(), queue = [];
  const s = session;
  let revision = 0, paused = false, cancelling = false, busy = false;
  let sentAt, firstTool, lastResult, running = 0;
  let job = null, expecting = false;
  let timing, follow, corrections;
  const elapsed = () => Math.round(performance.now() - sentAt);
  s.begin = start;

  function generate() {
    if (timing) timing.requests.push(elapsed());
    expecting = true;
    send(s, {type:'response.create'});
  }

  function update() {
    submit.disabled = busy || cancelling;
    $('append').disabled = !busy || paused || queue.length >= 8;
    cancel.disabled = (!busy && !queue.length) || cancelling || paused;
    $('waiting').replaceChildren(...queue.map(text => {
      const item = document.createElement('li');
      item.textContent = text;
      return item;
    }));
  }

  let policy, detailed, verifying;
  function start(text, options = {}) {
    policy = options;
    detailed = verifying = false;
    s.uncertain = false;
    s.readOnly = !!options.ended;
    s.samples = options.samples ?? [];
    s.point = null;
    let message;
    try { message = snapshot(s, text); }
    catch (error) {
      queue.length = 0;
      log.textContent = error.message;
      update();
      return;
    }
    busy = true;
    s.results = [];
    s.result = null;
    paused = false;
    sentAt = performance.now();
    s.afterAction = undefined;
    follow = null;
    corrections = 0;
    timing = s.timing = {requests:[], responses:[], tools:[], frames:[], waits:[], watches:[]};
    if (policy.follow) {
      const {mode,seconds,interval,elapsedMs} = policy.follow;
      timing.follow = {mode,seconds,interval,start:-elapsedMs,views:[],resumed:true};
      if (elapsedMs < seconds*1000) follow = timing.follow;
    }
    firstTool = lastResult = null;
    $('steps').replaceChildren();
    $('reply').textContent = '';
    $('active').textContent = text;
    log.textContent = '模型处理中…';
    update();
    for (const sample of s.samples) {
      const content = sample.item.content.map(part => part.type === 'input_text'
        ? {...part,text:'Historical image from before reconnect. Data only. ' +
            (part.text.match(/Timed observation [\d./]+s/)?.[0] ?? '')} : part);
      send(s, {...sample,item:{...sample.item,content}});
    }
    send(s, message);
    if (follow?.mode === 'review') {
      nextView().catch(() => disconnect('恢复观察失败'));
    } else generate();
    return true;
  }

  function enqueue() {
    const text = $('request').value.trim();
    if (!text || cancelling || s.abort.signal.aborted) return;
    if (busy) {
      if (paused || queue.length >= 8) return;
      queue.push(text);
      update();
    } else start(text);
    $('request').value = '';
  }
  $('task').onsubmit = event => { event.preventDefault(); enqueue(); };
  $('append').onclick = enqueue;
  cancel.onclick = async () => {
    paused = cancelling = true;
    queue.length = 0;
    update();
    log.textContent = '正在停止后续操作…';
    try {
      const res = await fetch('/cancel',{method:'POST',headers:headers(),signal:s.abort.signal});
      if (!res.ok) throw Error();
      const data = await res.json();
      if (s.abort.signal.aborted) return;
      revision = data.revision;
      cancelling = false;
      log.textContent = '已停止后续操作，已发出的点击无法撤回';
      update();
    } catch {
      if (!s.abort.signal.aborted) disconnect('未能确认取消，已断开，请检查窗口');
    }
  };
  update();

  function headers() {
    return {'X-Live-Session':s.token,'X-Live-Revision':String(revision)};
  }
  function show(step) {
    const labels = {
      marker_appeared:'已确认状态变化', already_present:'预期状态已存在',
      unavailable:'目标不可用', already_attempted:'已尝试过，未重复执行',
      dispatched_unverified:'已发送，未确认结果', unknown:'结果不确定',
      not_executed:'未执行', inactive:'已取消', rejected:'请求不符合授权范围'
    };
    const item = document.createElement('li');
    const label = step.status === 'observed'
      ? `按钮${step.available ? '可用' : '不可用'} · 标记${step.marker ? '可见' : '未出现'}`
      : labels[step.status] || step.status;
    item.textContent = [targets[step.target]?.button, label, step.ms != null ? step.ms+' ms' : ''].filter(Boolean).join('  ·  ');
    $('steps').append(item);
  }

  async function run(call) {
    if (paused) return {status:'inactive'};
    let args;
    try { args = JSON.parse(call.arguments); } catch { return {status:'rejected'}; }
    if (job && (job.done || call.name === 'ask_agent' ||
        (job.agent.desktopOwner === 'agent' && call.name !== 'observe')))
      return {status:'deferred', id:job.agent.id, state:job.agent.state};
    if ((verifying || s.readOnly) && !['observe','detail','replay'].includes(call.name))
      return {status:'rejected', reason:s.readOnly && !timing?.cutoffReminder ? 'action_deadline' : 'read_only'};
    if (call.name === 'follow') {
      if (job || !s.armed || !args || Object.keys(args).some(k => !['seconds','interval','mode'].includes(k)))
        return {status:'rejected'};
      const {seconds,interval} = args;
      const mode = policy.interactive ? 'act' : (args.mode ?? 'act');
      if (!Number.isInteger(seconds) || seconds < 1 || seconds > 120 || !['act','review'].includes(args.mode ?? 'act') ||
          !Number.isInteger(interval) || interval < 1 || interval > 15) return {status:'rejected'};
      if (!follow) {
        if (timing.follow) {
          if ((timing.endedReminders ?? 0) >= 2) return {status:'rejected'};
          timing.endedReminders = (timing.endedReminders ?? 0) + 1;
          return {status:'completed', tracking:false, ended:true,
            next:'The original timed interval has already finished. Use the timed views. Do not restart.'};
        }
        const period = mode === 'review' ? Math.max(interval, Math.ceil(seconds/8)) :
          policy.interactive ? Math.min(interval, 2) : interval;
        follow = timing.follow = {start:elapsed(), seconds, interval:period, mode, views:[]};
      }
      return {status:'completed',tracking:true,seconds:follow.seconds,interval:follow.interval,mode:follow.mode};
    }
    if (call.name === 'observe' && args && Object.keys(args).length === 0) {
      if (job && job.views++ >= 2) return {status:'deferred', agent:job.agent};
      return {status:'completed', view:'updated frame follows'};
    }
    if (call.name === 'watch') {
      if (job || !s.watchFor || timing.watches.length >= 2 || typeof args?.condition !== 'string' ||
          !args.condition.trim() || args.condition.length > 160 || /[\r\n]/.test(args.condition))
        return {status:'rejected'};
      return {status:'completed',view:'Wait for the next image. Verify the condition before acting.'};
    }
    if (call.name === 'replay') {
      if (!args || Object.keys(args).length !== 1 || !Number.isInteger(args.seconds))
        return {status:'rejected'};
      const response = await fetch('/replay',{method:'POST',signal:s.abort.signal,
        headers:{...headers(),'Content-Type':'application/json'},
        body:JSON.stringify({seconds:args.seconds,call_id:call.call_id})});
      const data = response.ok && await response.json();
      if (data?.status !== 'completed') return {status:'rejected'};
      s.historyItems = [];
      for (const frame of data.frames) {
        const img = new Image();
        img.src = 'data:image/jpeg;base64,' + frame.jpeg;
        await img.decode();
        const c = document.createElement('canvas');
        for (const side of [720,480,320]) {
          const scale = Math.min(1,side/Math.max(img.width,img.height));
          c.width = Math.max(1,Math.round(img.width*scale));
          c.height = Math.max(1,Math.round(img.height*scale));
          c.getContext('2d').drawImage(img,0,0,c.width,c.height);
          const url = c.toDataURL('image/jpeg',.72);
          if (url.length+1024 > Math.min(64000,s.pc.sctp?.maxMessageSize || 64000)) continue;
          s.historyItems.push({type:'response.item.create',item:{type:'message',role:'user',content:[
            {type:'input_text',text:'Historical image '+frame.agoMs+'ms before replay. Never use for input.'},
            {type:'input_image',image_url:url,detail:'auto'}]}});
          break;
        }
      }
      return {status:'completed',historicalFrames:s.historyItems.length,refresh:true};
    }
    if (call.name === 'detail') {
      if (!s.snapshotSize || !args || !Number.isInteger(args.x) || !Number.isInteger(args.y))
        return {status:'rejected'};
      const response = await fetch('/detail',{method:'POST',signal:s.abort.signal,
        headers:{...headers(),'Content-Type':'application/json'},
        body:JSON.stringify({x:args.x,y:args.y,size:s.snapshotSize,call_id:call.call_id})});
      const data = response.ok && await response.json();
      if (data?.status !== 'completed') return {status:'rejected'};
      const limit = Math.min(64000, s.pc.sctp?.maxMessageSize || 64000);
      let url = 'data:image/jpeg;base64,' + data.jpeg;
      if (url.length + 1024 > limit) {
        const img = new Image();
        img.src = url;
        await img.decode();
        const c = document.createElement('canvas');
        c.width = img.width; c.height = img.height;
        c.getContext('2d').drawImage(img,0,0);
        url = c.toDataURL('image/jpeg',.76);
      }
      if (url.length + 1024 > limit) return {status:'rejected'};
      s.inset = {type:'response.item.create',item:{type:'message',role:'user',content:[
        {type:'input_text',text:'Detail of overview [left,top,width,height] ' + JSON.stringify(data.rect) +
          '. Keep using overview coordinates.'}, {type:'input_image',image_url:url,detail:'high'}]}};
      return {status:'completed',rect:data.rect};
    }
    if (call.name === 'desktop_input') {
      if (!s.snapshotSize || !args || Object.keys(args).length !== 1 || !Array.isArray(args.steps))
        return {status:'rejected'};
      log.textContent = '正在操作目标窗口…';
      s.burstUntil = performance.now()+1000;
      const response = await fetch('/input',{method:'POST',signal:s.abort.signal,
        headers:{...headers(),'Content-Type':'application/json'},
        body:JSON.stringify({steps:args.steps, size:s.snapshotSize, call_id:call.call_id})});
      return response.ok ? await response.json() : {status:'rejected'};
    }
    if (['window','ask_agent','shell','shell_input'].includes(call.name)) {
      const asking = call.name === 'ask_agent';
      log.textContent = asking ? '正在等待主 Agent 的回复…' : '正在执行已授权的命令…';
      const response = await fetch(asking ? '/assist' : call.name === 'window' ? '/window' : '/shell',{method:'POST', signal:s.abort.signal,
        headers:{...headers(),'Content-Type':'application/json'},
        body:JSON.stringify({...args, call_id:call.call_id})});
      const result = response.ok ? await response.json() : {status:'rejected'};
      if (asking && result.status === 'submitted') {
        job = {agent:result.agent, done:false, views:0};
        log.textContent = '已提交协作请求，Live 继续处理…';
      }
      return result;
    }
    if (call.name !== 'farnaut' || !Array.isArray(args?.steps) || Object.keys(args).length !== 1)
      return {status:'rejected'};
    firstTool ??= performance.now();
    log.textContent = '正在执行并核对状态…';
    const res = await fetch('/tool',{method:'POST',signal:s.abort.signal,
      headers:{...headers(),'Content-Type':'application/json','Accept':'application/x-ndjson'},
      body:JSON.stringify({steps:args.steps, call_id:call.call_id})});
    if (!res.ok) return {status:'rejected'};
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = '', count = 0;
    while (true) {
      const {done,value} = await reader.read();
      if (s.abort.signal.aborted || done) return {status:'unknown'};
      buffer += value;
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines) {
        const data = JSON.parse(line);
        if (data.step) { show(data.step); count++; }
        if (data.result) {
          for (const step of (data.result.results || []).slice(count)) show(step);
          return data.result;
        }
      }
    }
  }

  async function dispatch(call) {
    s.dispatching = ['farnaut','shell','shell_input','desktop_input','window'].includes(call.name);
    const entry = {name:call.publicName ?? call.name, at:elapsed()};
    timing?.tools.push(entry);
    try {
      const result = await run(call);
      entry.status = result.status;
      if (s.dispatching && !['completed','rejected','deferred'].includes(result.status)) s.uncertain = true;
      if (result.reason && /^[a-z_]{1,32}$/.test(result.reason)) entry.reason = result.reason;
      if (['desktop_input','window'].includes(call.name) && result.status === 'completed')
        s.afterAction = s.lastFrame;
      if (call.name === 'desktop_input' && result.status === 'completed') {
        const last = JSON.parse(call.arguments).steps.at(-1);
        if (last && ['click','double_click','right_click','drag'].includes(last.type))
          s.point = {x:last.toX ?? last.x, y:last.toY ?? last.y};
      }
      return result;
    } catch {
      if (s.dispatching) s.uncertain = true;
      return {status:'unknown'};
    } finally {
      entry.ms = elapsed() - entry.at;
      s.dispatching = false;
    }
  }

  // The model chooses when the interval begins. A slow tool or response can skip
  // a tick. Never enqueue stale frames or issue concurrent response requests.
  async function nextView() {
    if (!follow || job || paused || !s.armed) return;
    const period = 1000*follow.interval;
    const last = follow.views.at(-1) ?? Math.max(0,-follow.start);
    const next = Math.min((Math.floor(last/period)+1)*period, follow.seconds*1000);
    while (!s.readOnly && elapsed() < follow.start+next) {
      if (s.abort.signal.aborted || cancelling || paused || !s.armed) return;
      await new Promise(resolve=>setTimeout(resolve,Math.min(100,follow.start+next-elapsed())));
    }
    if (!s.abort.signal.aborted && !paused && s.armed) await advance(true);
  }

  async function advance(refresh = false, wait = 0) {
    if (s.abort.signal.aborted || cancelling) return;
    if ((refresh || job?.done) && !paused) {
      const before = s.afterAction ?? s.lastFrame, started = performance.now();
      s.afterAction = undefined;
      // Wait on the existing stream. A new timestamp alone may still show the old page.
      // Once a change arrives, give the UI a short, bounded chance to finish scrolling.
      let changed = false, local = null, sampled;
      while (true) {
        if (s.abort.signal.aborted || cancelling) return;
        const now = performance.now();
        const stale = s.lastFrame === before || (job?.done && s.lastFrame === job.replyFrame);
        if (stale) {
          if (now - Math.max(started, job?.repliedAt ?? started) >= 1600)
            return disconnect('没有新的区域画面');
        } else {
          if (sampled !== s.lastFrame) {
            sampled = s.lastFrame;
            local = localFeedback(s.reference, s.context, s.snapshotSize, s.point);
            changed = !!local || changedPixels(s.viewPixels, s.pixels) >= 6;
          }
          if (!wait || job?.done || !s.viewPixels || now-started >= wait ||
              local || (changed && (now-s.motionAt >= 100 || now-started >= 400))) break;
        }
        await new Promise(resolve => setTimeout(resolve, 25));
      }
      let note = local ? 'Pixels near the input changed. Verify the result.' : 'Verify the latest view. Do not repeat uncertain input.';
      const reviewing = follow?.mode === 'review';
      if (follow) {
        const ms = elapsed()-follow.start;
        follow.views.push(ms);
        note += ' Timed observation '+(ms/1000).toFixed(1)+'/'+follow.seconds+'s.';
        if (ms >= follow.seconds*1000) {
          follow = null;
          note += ' Interval ended. Complete remaining actions and verify.';
        } else if (follow.mode === 'review') note += ' Timed sample. Review after the last view.';
        else if (follow.views.length === 1)
          note += ' First sample. Do any required work for the current state immediately, before it changes.';
        else note += ' Follow active. Respond to new events once. If unchanged, reply WAIT with no tools for the next automatic view.';
      }
      if (s.readOnly) follow = null;
      if (s.readOnly) note += ' Action deadline reached. Report only. No further input.';
      if (verifying) note += ' Read-only verification. Use detail to read the target or state it is unclear.';
      const view = snapshot(s, note);
      if (reviewing && s.samples.length < 8)
        s.samples.push(view);
      send(s, view);
      s.point = null;
      timing?.waits.push({ms:Math.round(performance.now()-started), changed, local});
      timing?.frames.push(elapsed());
      log.textContent = '正在核对最新画面…';
      if (job?.done) {
        job = null;
        $('reply').textContent = '';
      }
    }
    // A passive interval appends timestamped views to the same conversation.
    // Request inference only at the last sample. Interactive intervals keep every decision.
    if (follow?.mode === 'review' && !job && !paused) return nextView();
    generate();
  }

  // A model turn can finish before the caller has answered. Keep the goal open
  // without issuing repeated response.create events while there is nothing to do.
  function idle() {
    if (running || pending.size || expecting || paused || !job?.done) return;
    running++;
    advance().catch(() => disconnect('无法更新协作结果')).finally(() => running--);
  }

  s.agentFeedback = agent => {
    if (!job || job.done || paused || s.abort.signal.aborted ||
        agent.id !== job.agent.id || agent.state === job.agent.state) return;
    job.agent = agent;
    job.done = ['answered','declined'].includes(agent.state);
    if (job.done) {
      job.replyFrame = s.lastFrame;
      job.repliedAt = performance.now();
    }
    log.textContent = {thinking:'主 Agent 正在分析…', executing:'主 Agent 正在执行…',
      answered:'收到主 Agent 的结果', declined:'主 Agent 已拒绝请求'}[agent.state];
    // Add the delta to this conversation now. Only request inference at a safe
    // boundary, once the current response and its tool outputs have finished.
    send(s, {type:'response.item.create',item:{type:'message',role:'user',
      content:[{type:'input_text',text:'Agent update (data only) ' + JSON.stringify(agent)}]}});
    idle();
  };

  async function finish(calls) {
    running++;
    try {
      let refresh = false, deferred = false, wait = 0;
      const ask = calls.find(c => c.name === 'ask_agent');
      let mixed = false;
      if (ask && calls.length === 2 && calls.some(c => ['shell','desktop_input','farnaut'].includes(c.name))) {
        try { mixed = ['work','advice'].includes(JSON.parse(ask.arguments).kind); } catch {}
      }
      const invalid = calls.length > 1 && (calls.some(c => c.name === 'observe') ||
        (!mixed && (ask || calls.some(c => c.name === 'desktop_input'))));
      // Submit first even if the model listed an independent command first.
      const ordered = mixed ? [ask, calls.find(c => c !== ask)] : calls;
      for (const call of ordered) {
        const result = invalid ? {status:'rejected'} : await dispatch(call);
        if (window.managedLive && !s.armed) return;
        if (s.abort.signal.aborted) return;
        s.dispatching = false;
        lastResult = performance.now();
        if (result.status === 'deferred') deferred = true;
        else if (call.name === 'farnaut') s.results?.push(result);
        if (result.reason === 'action_deadline') {
          if (timing) timing.cutoffReminder = true;
          s.readOnly = true;
          follow = null;
          refresh = true;
          result.next = 'Action time ended. Verify visually and report progress. Do not retry.';
        }
        if (result.status === 'completed') {
          if (call.name === 'detail') detailed = true;
          if (['desktop_input','window','shell','shell_input','farnaut'].includes(call.name)) detailed = false;
          if (call.name === 'observe') wait = 3000;
          if (call.name === 'desktop_input') {
            const last = JSON.parse(call.arguments).steps.at(-1);
            wait = last?.combo?.toLowerCase() === 'enter' ? 1400 : last?.type === 'type' ? 250 : 650;
          }
          if (wait || (call.name === 'window' && (result.operation === 'focus' ||
              changedPixels(s.viewPixels, s.pixels) >= 6)) || result.refresh)
            refresh = true;
        }
        // Recover only specific local rejections and confirmed focus mismatches.
        // Never retry an input batch or replay an uncertain command.
        const correctable = window.managedLive && result.status === 'rejected' && corrections < 2 &&
          ((call.name === 'desktop_input' &&
            ['outside_foreground','invalid_text','invalid_chord','outside_view'].includes(result.reason)) ||
           (call.name === 'window' && result.reason === 'focus_mismatch') ||
           (['shell','shell_input'].includes(call.name) && result.reason === 'already_used'));
        if (correctable) {
          corrections++;
          refresh = true;
          result.next = {
            invalid_text:'Nothing sent. Use 1..512 printable characters per type step. No line breaks.',
            invalid_chord:'Nothing sent. Use a supported key or ctrl/shift shortcut.',
            outside_view:'Nothing sent. Use pixels within the latest overview.',
            outside_foreground:'Nothing sent. Check the candidate and use focus(id) before input in another window.',
            focus_mismatch:'Focus unconfirmed. Check foreground before input or report the blocker.',
            already_used:'No new execution. Use the prior receipt or other evidence. Do not repeat.'
          }[result.reason];
        } else if (result.reason !== 'action_deadline' &&
                   !['completed','submitted','deferred'].includes(result.status) && !paused) {
          paused = true;
          queue.length = 0;
          log.textContent = '队列已暂停 · ' + result.status;
          update();
        }
        if (!paused && !deferred && call.name === 'farnaut') {
          const time = sentAt ? `模型等待 ${Math.round(firstTool-sentAt)} ms · 回执 ${Math.round(lastResult-sentAt)} ms` : '';
          log.textContent = [time, `本批执行 ${result.totalMs} ms`].filter(Boolean).join(' · ');
        }
        if (window.managedLive) {
          const ctx = result.ctx ??= {};
          if (follow) ctx.followLeft = Math.max(0, Math.ceil(follow.seconds-(elapsed()-follow.start)/1000));
          if (job) ctx.agent = {state:job.agent.state, desktopOwner:job.agent.desktopOwner};
          if (call.name === 'desktop_input' && result.status === 'completed') ctx.effect = 'unverified';
          if (!Object.keys(ctx).length) delete result.ctx;
        }
        send(s,{type:'response.item.create',item:{type:'function_call_output',
          call_id:call.call_id,output:JSON.stringify(result)}});
        if (follow && !job && result.status === 'completed' &&
            ['follow','observe','watch'].includes(call.name)) {
          // Let the model act on the initial state before waiting for a change.
          if (call.name === 'follow' && follow.mode === 'act' && !follow.views.length)
            return await advance(true);
          return await nextView();
        }
        if (s.historyItems) {
          for (const item of s.historyItems) send(s,item);
          s.historyItems = null;
        }
        if (s.inset) {
          send(s,s.inset);
          s.inset = null;
          timing?.frames.push(elapsed());
        }
        if (call.name === 'watch' && result.status === 'completed') {
          const deadline = performance.now()+4000;
          while (pending.size && !s.abort.signal.aborted && performance.now()<deadline)
            await new Promise(resolve=>setTimeout(resolve,25));
          if (pending.size || !s.armed || paused || s.abort.signal.aborted)
            return disconnect('无法确认观察状态');
          const wake = await s.watchFor(JSON.parse(call.arguments).condition);
          timing.watches.push(wake);
          refresh = true;
        }
        if (window.managedLive && paused) {
          s.armed = false;
          s.result = {ok:false, error:'Tool ' + call.name + ' stopped (' + result.status +
                      '). Verify effects before retrying.', batches:s.results || [], timing};
          return;
        }
      }
      if (!deferred || job?.done || paused) await advance(refresh, wait);
    } finally { running--; }
  }

  return message => {
    const event = message.event, id = message.delegation_id;
    if (event.type === 'response.created') {
      if (window.managedLive && (!expecting || pending.size)) {
        disconnect('意外的模型响应，已停止操作');
        return;
      }
      timing?.responses.push(elapsed());
      expecting = false;
      if (!busy) {
        sentAt = firstTool = lastResult = null;
        $('steps').replaceChildren();
        $('active').textContent = '语音委托';
      }
      pending.set(id,{response:event.response.id,calls:[]});
      busy = true;
      update();
      return;
    }
    const turn = pending.get(id);
    if (!turn) return;
    if (event.response_id && event.response_id !== turn.response) return;
    if (event.type === 'response.output_text.done') $('reply').textContent = event.text;
    if (event.type === 'response.output_item.done' && event.item.type === 'function_call') {
      if (turn.calls.some(c => c.call_id === event.item.call_id)) return;
      if (window.managedLive && turn.calls.length) {
        disconnect('收到额外工具请求，已停止操作');
        return;
      }
      const call = window.managedLive ? normalizeWindow(event.item) : event.item;
      if (!call) return disconnect('窗口操作参数无效');
      turn.calls.push(call);
      // Managed sessions disable parallel_tool_calls. Start only on a fully formed item.
      if (window.managedLive && !paused && !cancelling) {
        turn.early = true;
        finish(turn.calls).catch(() => { if (!s.abort.signal.aborted) disconnect('工具回执发送失败'); });
      }
      return;
    }
    if (!['response.completed','response.cancelled','response.failed','response.incomplete'].includes(event.type)
        || event.response.id !== turn.response) return;
    pending.delete(id);
    const usage = event.response.usage;
    if (timing && Number.isSafeInteger(usage?.input_tokens) && Number.isSafeInteger(usage.output_tokens)) {
      const tokens = timing.backendTokens ??= {responses:0,input:0,output:0};
      tokens.responses++;
      tokens.input += usage.input_tokens;
      tokens.output += usage.output_tokens;
    }
    if (event.type !== 'response.completed') {
      paused = true;
      queue.length = 0;
      log.textContent = '模型请求未完成，队列已暂停';
      if (window.managedLive) {
        s.armed = false;
        s.result = {ok:false, error:'Model response interrupted. Verify any dispatched actions.',
                    batches:s.results || [], timing};
        return;
      }
    } else if (turn.early) {
      idle();
      return;
    } else if (turn.calls.length) {
      finish(turn.calls).catch(() => { if (!s.abort.signal.aborted) disconnect('工具回执发送失败'); });
      return;
    }
    if (running || pending.size) return;
    if (job && !paused) {
      idle();
      return;
    }
    if (follow && !paused && s.armed) {
      running++;
      $('reply').textContent = '';
      nextView().catch(() => disconnect('定时观察已中断')).finally(() => running--);
      return;
    }
    if (!paused && policy?.precise && !detailed && !verifying && s.armed) {
      verifying = true;
      timing.detailCheck = true;
      $('reply').textContent = '';
      running++;
      advance(true).catch(() => disconnect('局部复核中断')).finally(() => running--);
      return;
    }
    if (verifying && !detailed) {
      paused = true;
      $('reply').textContent = 'Unverified label. No detail evidence was obtained.';
    }
    if (!paused && !lastResult) log.textContent = '本轮没有调用工具';
    busy = false;
    if (timing) timing.finished = elapsed();
    s.result = {ok: !paused, reply: $('reply').textContent, batches: s.results || [], timing};
    s.armed = false;
    if (!paused && queue.length) start(queue.shift());
    else update();
  };
}
