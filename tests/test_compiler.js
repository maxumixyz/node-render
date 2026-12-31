"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const sourcePath = path.join(__dirname, "..", "scripts", "node_render.js");
const source = fs.readFileSync(sourcePath, "utf8");
const copy = value => JSON.parse(JSON.stringify(value));
const workerID = index => `01234567-89ab-cdef-0123-${index.toString(16).padStart(12, "0")}`;
let checked = 0;

function compile(overrides = {}, count = 2, options = {}) {
  let sequence = 0;
  const sandbox = {
    author: {
      Task(name, type) {
        const task = {
          name, type, commands: [], dependencies: [],
          addCommand(command) { this.commands.push(command); },
          addDependency(dependency) { this.dependencies.push(dependency); },
        };
        if (!options.noTaskUUID) task.uUID = workerID(++sequence);
        return task;
      },
      Command(name, parameters) { return {name, parameters}; },
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, {filename: sourcePath});
  const job = {
    jobID: "fedcba98-7654-3210-fedc-ba9876543210",
    settings: {
      runtime_version: "0.4.5", engine: "CYCLES", mode: "STILL", frames: "1", total_samples: 1000,
      nodes_json: JSON.stringify(Array.from({length: count}, (_, index) => ({id: workerID(index), name: `Computer ${index + 1}`}))),
      manager_url: "http://127.0.0.1:8080/", runtime_path: "Z:/renders/.node-render/runtime/0.3.0/worker.py",
      submission_token: "11111111-2222-4333-8444-555555555555", output_label: "Example Scene", submitted_at: "20261205T060000Z",
      generations_json: JSON.stringify(Object.fromEntries(Array.from({length: count}, (_, index) => [workerID(index), 0]))),
      project_key: "portable-project-key", learning_mode: "AUTO", cooperative_allowed: true,
      render_output_root: "Z:/renders", scene: "Scene", blendfile: "Z:/projects/scene.blend", format: "PNG",
      ...overrides,
    },
    tasks: [],
    addTask(task) { this.tasks.push(task); },
  };
  if (options.noJobUUID) delete job.jobID;
  sandbox.job = job;
  vm.runInContext("compileJob(job)", sandbox);
  return {job, sandbox};
}

function argument(task, key) {
  const args = task.commands[0].parameters.args;
  const index = args.indexOf(key);
  assert.notEqual(index, -1, `Missing ${key}`);
  return args[index + 1];
}

function taskConfig(task) {
  return JSON.parse(argument(task, "--config"));
}

function check(name, callback) {
  callback();
  checked += 1;
  process.stdout.write(`PASS ${name}\n`);
}

check("1, 2, 3 and 32 computers use ordinary Blender tasks", () => {
  for (const count of [1, 2, 3, 32]) {
    const {job} = compile({}, count);
    assert.equal(job.tasks.length, count === 1 ? 1 : count + 1);
    for (const task of job.tasks) {
      assert.equal(task.type, "blender");
      assert.equal(task.commands.length, 1);
      assert.equal(task.commands[0].name, "blender-render");
      assert.equal(argument(task, "--task-id"), task.uUID);
      assert.equal(taskConfig(task).nodes.length, count);
      assert.equal(taskConfig(task).job_id, job.jobID);
      assert.ok(argument(task, "--python-expr").includes("runpy.run_path(runtime"));
      assert.equal(taskConfig(task).version, "0.4.5");
      assert.equal(taskConfig(task).frame_count, 1);
    }
    if (count > 1) {
      const finish = job.tasks.at(-1);
      assert.equal(argument(finish, "--phase"), "merge");
      assert.deepEqual(finish.dependencies, job.tasks.slice(0, -1));
    }
  }
});

check("long animation uses persistent sessions and a completion task", () => {
  const {job} = compile({mode: "ANIMATION", frames: "1-12"}, 3);
  assert.equal(job.tasks.length, 4);
  job.tasks.slice(0, -1).forEach(task => {
    assert.equal(argument(task, "--phase"), "sequence");
    assert.equal(taskConfig(task).frame, 1);
    assert.deepEqual(taskConfig(task).frame_plan, {start: 1, end: 12, step: 1});
    assert.equal(task.dependencies.length, 0);
  });
  assert.equal(argument(job.tasks.at(-1), "--phase"), "sequence-finish");
  assert.deepEqual(job.tasks.at(-1).dependencies, job.tasks.slice(0, -1));
  const single = compile({mode: "ANIMATION", frames: "1-8"}, 1).job;
  assert.equal(single.tasks.length, 2);
  assert.equal(argument(single.tasks[0], "--phase"), "sequence");
});

check("short animation and explicit cooperation respect frame barriers", () => {
  const short = compile({mode: "ANIMATION", frames: "1,3"}, 3).job;
  assert.deepEqual(short.tasks.map(task => argument(task, "--phase")), ["sequence","sequence","sequence-finish"]);
  for (const mode of ["SAMPLES"]) {
    const {job} = compile({mode, frames: "1,3"}, 3);
    assert.equal(job.tasks.length, 8);
    const firstMerge = job.tasks[3];
    const secondMerge = job.tasks[7];
    for (const task of job.tasks.slice(4, 7)) {
      assert.deepEqual(task.dependencies, [firstMerge]);
      assert.equal(taskConfig(task).frame, 3);
    }
    assert.deepEqual(secondMerge.dependencies, job.tasks.slice(4, 7));
  }
  const explicit = compile({mode: "SAMPLES", frames: "1-5"}, 2).job;
  assert.equal(explicit.tasks.length, 15);
});

check("unsupported cooperation falls back to whole frames", () => {
  for (const mode of ["STILL", "ANIMATION", "SAMPLES"]) {
    const {job} = compile({mode, frames: mode === "STILL" ? "1" : "1-4", cooperative_allowed: false});
    assert.equal(job.tasks.length, mode === "STILL" ? 1 : 3);
    if (mode === "STILL") assert.equal(argument(job.tasks[0], "--phase"), "frame");
    else {
      assert.ok(job.tasks.slice(0, -1).every(task => argument(task, "--phase") === "sequence"));
      assert.equal(argument(job.tasks.at(-1), "--phase"), "sequence-finish");
    }
  }
});

check("negative, duplicate and stepped frame expressions normalize correctly", () => {
  const {sandbox} = compile();
  assert.deepEqual(copy(vm.runInContext("parseFrames('-3--1,2,4-6,-1')", sandbox)), [-3, -2, -1, 2, 4, 5, 6]);
  assert.deepEqual(copy(vm.runInContext("parseFrames('1,4,7,10')", sandbox)), [1, 4, 7, 10]);
  assert.deepEqual(copy(vm.runInContext("parseFrames('-1048574--1048573,1048574')", sandbox)), [-1048574, -1048573, 1048574]);
  const job = compile({mode: "ANIMATION", frames: "-3,-1,1,3,5"}).job;
  assert.deepEqual(taskConfig(job.tasks[0]).frame_plan, {start: -3, end: 5, step: 2});
  const irregular = compile({mode: "ANIMATION", frames: "-3,-1,2,8"}).job;
  assert.deepEqual(taskConfig(irregular.tasks[0]).frame_plan, {frames: [-3, -1, 2, 8]});
});

check("regular large animations stay compact and oversized argv is rejected", () => {
  const regular = compile({mode: "ANIMATION", frames: "0-9999"}, 32).job;
  assert.equal(regular.tasks.length, 33);
  assert.deepEqual(taskConfig(regular.tasks[0]).frame_plan, {start: 0, end: 9999, step: 1});
  assert.ok(argument(regular.tasks[0], "--config").length < 22000);
  const irregular = Array.from({length: 10000}, (_, index) => index * 3 + index % 2).join(",");
  assert.throws(() => compile({mode: "ANIMATION", frames: irregular}, 2));
});

check("frame bounds and job expansion are enforced", () => {
  const {sandbox} = compile();
  for (const expression of ["", "1,", "a", "4-1", "1-4:2", "-1048575", "1048575", "0-10000"]) {
    sandbox.expression = expression;
    assert.throws(() => vm.runInContext("parseFrames(expression)", sandbox));
  }
  assert.equal(vm.runInContext("parseFrames('0-9999').length", sandbox), 10000);
  assert.throws(() => compile({frames: "1,2"}));
});

check("UUID shape and case duplicates cannot define duplicate machines", () => {
  assert.throws(() => compile({nodes_json: JSON.stringify([{id: "-".repeat(36)}])}));
  assert.throws(() => compile({nodes_json: JSON.stringify([{id: "a".repeat(36)}])}));
  assert.throws(() => compile({nodes_json: JSON.stringify([{id: workerID(0)}, {id: workerID(0).toUpperCase()}])}));
  const job = compile({nodes_json: JSON.stringify([{id: workerID(0).toUpperCase()}])}).job;
  assert.equal(taskConfig(job.tasks[0]).nodes[0].id, workerID(0));
});

check("invalid settings fail before commands are authored", () => {
  const cases = [
    {runtime_version: "0.3.1"}, {runtime_version: "0.4.1"}, {runtime_version: "0.4.4"}, {engine: "BLENDER_EEVEE_NEXT"}, {mode: "UNKNOWN"}, {learning_mode: "INVALID"},
    {total_samples: 0}, {total_samples: 1.5}, {total_samples: 16777217},
    {format: "FFMPEG"}, {nodes_json: "[]"}, {nodes_json: "{}"}, {nodes_json: "not json"},
    {scene: ""}, {scene: "Scene\u0000evil"}, {runtime_path: "x\ny"}, {project_key: ""},
    {submission_token: "../bad"}, {submitted_at: "2026-12-05"}, {generations_json: "[]"}, {generations_json: "{}"},
    {manager_url: "http://"}, {manager_url: "file:///tmp/manager"},
    {manager_url: "http://user:password@host:8080"}, {manager_url: "https://host/?query=yes"},
  ];
  for (const settings of cases) assert.throws(() => compile(settings), JSON.stringify(settings));
  assert.throws(() => compile({}, 33));
  assert.throws(() => compile({}, 2, {noJobUUID: true}));
  assert.throws(() => compile({}, 2, {noTaskUUID: true}));
});

check("Unicode and quotes stay literal separate argv entries", () => {
  const scene = '日落 "camera"; $(touch NOPE)';
  const runtime = 'Z:\\共享 folder\\a "quoted"\\worker.py';
  const blendfile = 'Z:\\场景\\quote " and %TEMP%\\scene.blend';
  const name = '笔记本 "GPU"; $(unexpected)';
  const {job} = compile({scene, runtime_path: runtime, blendfile,
    render_output_root: "Z:\\共享 output\\", nodes_json: JSON.stringify([{id: workerID(0), name}, {id: workerID(1), name: "Desktop"}])});
  for (const task of job.tasks) {
    const parameters = task.commands[0].parameters;
    assert.equal(parameters.blendfile, blendfile);
    assert.equal(argument(task, "--scene"), scene);
    assert.equal(argument(task, "--runtime-path"), runtime);
    assert.ok(!argument(task, "--python-expr").includes(runtime));
    assert.equal(taskConfig(task).scene, scene);
    assert.equal(taskConfig(task).nodes[0].name, name);
    assert.equal(argument(task, "--job-root"), "Z:/共享 output/Example Scene/20261205T060000Z-11111111-fedcba98");
    assert.ok(!parameters.args.includes("--render-output"));
    assert.deepEqual(copy(parameters.argsBefore), []);
    assert.equal(parameters.exe, "{blender}");
    assert.equal(parameters.exeArgs, "{blenderArgs}");
  }
});


check("0.3.1 bootstrap preserves mapped, UNC and spaced runtime arguments", () => {
  for (const runtime of ["Z:/Shared Work/worker.py", "\\\\NAS\\render share\\worker.py", "//NAS/render share/worker.py"]) {
    const {job} = compile({runtime_path: runtime, render_output_root: "\\\\NAS\\render share"});
    const task = job.tasks[0];
    assert.equal(argument(task, "--runtime-path"), runtime);
    assert.ok(argument(task, "--job-root").startsWith("//NAS/render share/"));
    assert.ok(argument(task, "--python-expr").includes("os.path.normpath"));
    assert.ok(!task.commands[0].parameters.args.includes("--python"));
    assert.equal(argument(task, "--python-exit-code"), "1");
  }
});

check("readable output names are safe and retain exact internal identifiers", () => {
  const {job, sandbox} = compile({output_label: "../../CON.txt"});
  assert.equal(vm.runInContext("safeLabel('CON.txt')", sandbox), "Render-CON.txt");
  assert.equal(vm.runInContext("safeLabel('  .  ')", sandbox), "Render");
  const config = taskConfig(job.tasks[0]);
  assert.equal(config.job_id, job.jobID);
  assert.equal(config.submission_token, job.settings.submission_token);
  assert.ok(!config.output_relative_root.includes("../"));
  assert.equal(job.settings.render_output_path, argument(job.tasks[0], "--job-root") + "/frames");
  const other = compile({submission_token: "aaaaaaaa-2222-4333-8444-555555555555"}).job;
  assert.notEqual(argument(other.tasks[0], "--job-root"), argument(job.tasks[0], "--job-root"));
});

check("performance generations and frame counts reach every task unchanged", () => {
  const generations = {[workerID(0)]: 4, [workerID(1)]: 7};
  const {job} = compile({mode: "ANIMATION", frames: "1,3,5", generations_json: JSON.stringify(generations)});
  for (const task of job.tasks) {
    assert.deepEqual(taskConfig(task).history_generations, generations);
    assert.equal(taskConfig(task).frame_count, 3);
  }
  for (const value of [-1, 0.5, "1", null]) {
    assert.throws(() => compile({generations_json: JSON.stringify({...generations, [workerID(0)]: value})}));
  }
});

check("Manager component exposes the required typed version marker", () => {
  const {sandbox} = compile();
  const settings = copy(vm.runInContext("JOB_TYPE.settings", sandbox));
  assert.equal(settings.find(item => item.key === "runtime_version").default, "0.4.5");
  assert.ok(settings.every(item => item.default !== undefined));
});

check("packaged and source compiler scripts match", () => {
  const bundled = fs.readFileSync(path.join(__dirname, "..", "addon", "node_render", "resources", "node_render.js"), "utf8");
  assert.equal(bundled, source);
});

process.stdout.write(`\n${checked} compiler test groups passed.\n`);
