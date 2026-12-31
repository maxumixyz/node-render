// SPDX-License-Identifier: GPL-3.0-or-later

function submitted(key, fallback) {
  return "C.scene.get('node_render_submission', {}).get(" +
    JSON.stringify(key) + ", " + fallback + ")";
}

const JOB_TYPE = {
  label: "Node Render",
  description: "Whole-computer Cycles rendering with learned sample sharing and automatic frame distribution.",
  settings: [
    {key:"runtime_version",type:"string",required:true,visible:"hidden",editable:false,default:"0.4.5"},
    {key:"mode",type:"string",required:true,visible:"web",eval:submitted("mode", "'STILL'")},
    {key:"frames",type:"string",required:true,visible:"web",eval:submitted("frames", "str(C.scene.frame_current)")},
    {key:"total_samples",type:"int32",required:true,visible:"web",eval:submitted("total_samples", "C.scene.cycles.samples")},
    {key:"nodes_json",type:"string",required:true,visible:"hidden",eval:submitted("nodes_json", "'[]'")},
    {key:"manager_url",type:"string",required:true,visible:"hidden",eval:submitted("manager_url", "''")},
    {key:"runtime_path",type:"string",subtype:"file_path",required:true,visible:"hidden",eval:submitted("runtime_path", "''")},
    {key:"project_key",type:"string",required:true,visible:"hidden",eval:submitted("project_key", "''")},
    {key:"submission_token",type:"string",required:true,visible:"hidden",eval:submitted("submission_token", "''")},
    {key:"output_label",type:"string",required:true,visible:"hidden",eval:submitted("output_label", "''")},
    {key:"submitted_at",type:"string",required:true,visible:"web",eval:submitted("submitted_at", "''")},
    {key:"generations_json",type:"string",required:true,visible:"hidden",eval:submitted("generations_json", "'{}'")},
    {key:"learning_mode",type:"string",required:true,visible:"web",eval:submitted("learning_mode", "'AUTO'")},
    {key:"cooperative_allowed",type:"bool",required:true,visible:"hidden",eval:submitted("cooperative_allowed", "False")},
    {key:"render_output_root",type:"string",subtype:"dir_path",required:true,visible:"web",eval:submitted("render_output_root", "''")},
    {key:"render_output_path",type:"string",subtype:"file_path",editable:false,visible:"web"},
    {key:"scene",type:"string",required:true,visible:"web",eval:"C.scene.name"},
    {key:"blendfile",type:"string",required:true,visible:"web"},
    {key:"format",type:"string",required:true,visible:"web",eval:"C.scene.render.image_settings.file_format"},
    {key:"engine",type:"string",required:true,visible:"hidden",eval:"C.scene.render.engine"}
  ]
};

for (const setting of JOB_TYPE.settings) {
  if (setting.default === undefined) {
    setting.default = setting.type === "bool" ? false : (setting.type === "int32" ? 1 : "");
  }
}

function parseFrames(expression) {
  const frames = new Set();
  for (const entry of String(expression).split(",")) {
    const match = entry.trim().match(/^(-?\d+)(?:\s*-\s*(-?\d+))?$/);
    if (!match) throw "Invalid frame range.";
    const start = Number(match[1]);
    const end = match[2] === undefined ? start : Number(match[2]);
    if (start < -1048574 || end > 1048574 || end < start || end - start > 9999) {
      throw "Frame ranges must be ordered and contain at most 10000 frames.";
    }
    for (let frame = start; frame <= end; frame++) {
      frames.add(frame);
      if (frames.size > 10000) throw "Submit at most 10000 frames per job.";
    }
  }
  if (!frames.size) throw "No frames to render.";
  return Array.from(frames).sort((a, b) => a - b);
}

const RUNTIME_BOOTSTRAP = [
  "import os, sys, runpy",
  "args = sys.argv[sys.argv.index('--') + 1:]",
  "runtime = os.path.normpath(args[args.index('--runtime-path') + 1])",
  "if not os.path.isabs(runtime) or not os.path.isfile(runtime):",
  "    raise RuntimeError('Node Render shared runtime is inaccessible: ' + runtime)",
  "try:",
  "    print('NODE RENDER RUNTIME: ' + runtime, flush=True)",
  "except UnicodeEncodeError:",
  "    print('NODE RENDER RUNTIME: ' + runtime.encode('ascii', 'backslashreplace').decode('ascii'), flush=True)",
  "runpy.run_path(runtime, run_name='__main__')"
].join("\n");

function safeLabel(value) {
  let result = String(value).replace(/[<>:"/\\|?*\x00-\x1f\x7f]/g, "-")
    .replace(/\s+/g, " ").replace(/^[ .-]+|[ .-]+$/g, "");
  result = Array.from(result).slice(0, 48).join("").replace(/[ .]+$/g, "") || "Render";
  if (/^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$/i.test(result)) result = "Render-" + result;
  return result;
}

function compileJob(job) {
  const settings = job.settings;
  if (settings.runtime_version !== "0.4.5") throw "Update the Node Render add-on and Manager component to the same version.";
  if (settings.engine !== "CYCLES") throw "Node Render currently supports Cycles.";
  if (!["STILL", "ANIMATION", "SAMPLES"].includes(settings.mode)) throw "Invalid render mode.";
  if (!["AUTO", "REFRESH"].includes(settings.learning_mode)) throw "Invalid learning mode.";
  if (["FFMPEG", "AVI_RAW", "AVI_JPEG"].includes(settings.format)) throw "Choose an image output format such as PNG or OpenEXR.";
  if (!Number.isInteger(settings.total_samples) || settings.total_samples < 1 || settings.total_samples > 16777216) {
    throw "Invalid total sample count.";
  }
  const nodes = JSON.parse(settings.nodes_json);
  if (!Array.isArray(nodes) || nodes.length < 1 || nodes.length > 32) throw "Select 1–32 computers.";
  const ids = new Set();
  for (const node of nodes) {
    if (!node || typeof node.id !== "string" || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(node.id)) {
      throw "Computer identifiers must be unique Flamenco Worker UUIDs.";
    }
    node.id = node.id.toLowerCase();
    if (ids.has(node.id)) throw "Computer identifiers must be unique Flamenco Worker UUIDs.";
    ids.add(node.id);
  }
  const frames = parseFrames(settings.frames);
  if (settings.mode === "STILL" && frames.length !== 1) throw "Current Frame requires one frame.";
  for (const key of ["scene", "blendfile", "runtime_path", "render_output_root", "manager_url", "project_key"]) {
    if (!settings[key] || /[\x00-\x1f]/.test(settings[key])) throw "Missing or invalid " + key;
  }
  if (!/^https?:\/\/[^\s/?#@]+(?:\/[^\s?#]*)?$/i.test(settings.manager_url)) throw "Invalid Manager URL.";
  if (!job.jobID) throw "This Manager did not expose a job UUID.";
  if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(settings.submission_token || "")) throw "Invalid submission token.";
  if (!/^\d{8}T\d{6}Z$/.test(settings.submitted_at || "")) throw "Invalid UTC submission time.";
  const generations = JSON.parse(settings.generations_json);
  if (!generations || Array.isArray(generations) || typeof generations !== "object") throw "Invalid performance generations.";
  for (const node of nodes) {
    if (!Number.isInteger(generations[node.id]) || generations[node.id] < 0) throw "Missing or invalid performance generation.";
  }
  const label = safeLabel(settings.output_label);
  const relativeRoot = label + "/" + settings.submitted_at + "-" + settings.submission_token.slice(0, 8) + "-" + job.jobID.slice(0, 8);
  const output = String(settings.render_output_root).replace(/\\/g, "/").replace(/\/+$/, "") + "/" + relativeRoot;
  settings.render_output_path = output + "/frames";
  const cooperative = nodes.length > 1 && settings.cooperative_allowed && settings.mode !== "ANIMATION";
  const config = {
    version: "0.4.5", job_id: job.jobID, scene: settings.scene,
    samples: settings.total_samples, nodes: nodes.map(node => ({id:node.id, name:String(node.name || node.id)})),
    manager_url: settings.manager_url, project_key: settings.project_key,
    learning_mode: settings.learning_mode, mode: settings.mode,
    submission_token: settings.submission_token, output_label: label,
    submitted_at: settings.submitted_at, output_relative_root: relativeRoot,
    history_generations: generations, frame_count: frames.length
  };
  if (frames.length > 1 && !cooperative) {
    const step = frames[1] - frames[0];
    const regular = frames.every((frame, index) => frame === frames[0] + index * step);
    config.frame_plan = regular ? {start:frames[0], end:frames[frames.length - 1], step:step} : {frames:frames};
  }
  if (JSON.stringify(config).length > 22000) throw "This irregular frame list is too long; submit smaller ranges.";
  let previousMerge = null;
  function taskFor(name, phase, frame) {
    const task = author.Task(name, "blender");
    if (!task.uUID) throw "This Manager did not expose a task UUID.";
    const local = Object.assign({}, config, {frame:frame});
    task.addCommand(author.Command("blender-render", {
      exe:"{blender}", exeArgs:"{blenderArgs}", argsBefore:[], blendfile:settings.blendfile,
      args:["--scene", settings.scene, "--python-exit-code", "1",
            "--python-expr", RUNTIME_BOOTSTRAP,
            "--", "--runtime-path", settings.runtime_path, "--job-root", output,
            "--phase", phase, "--task-id", task.uUID,
            "--config", JSON.stringify(local)]
    }));
    return task;
  }
  if (frames.length > 1 && !cooperative) {
    const sessions = [];
    for (let index = 0; index < Math.min(nodes.length, frames.length); index++) {
      const task = taskFor("animation-session-" + (index + 1), "sequence", frames[0]);
      sessions.push(task);
      job.addTask(task);
    }
    const finish = taskFor("finish-animation", "sequence-finish", frames[0]);
    for (const task of sessions) finish.addDependency(task);
    job.addTask(finish);
    return;
  }
  for (const frame of frames) {
    if (!cooperative) {
      job.addTask(taskFor("frame-" + frame, "frame", frame));
      continue;
    }
    const renders = [];
    for (let slot = 0; slot < nodes.length; slot++) {
      const task = taskFor("frame-" + frame + "-part-" + (slot + 1), "samples", frame);
      if (previousMerge) task.addDependency(previousMerge);
      renders.push(task);
      job.addTask(task);
    }
    const merge = taskFor("frame-" + frame + "-finish", "merge", frame);
    for (const task of renders) merge.addDependency(task);
    job.addTask(merge);
    previousMerge = merge;
  }
}
