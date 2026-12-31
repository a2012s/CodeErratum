#!/usr/bin/env node
/**
 * 测试缺口扫描（PiMac 专用：Python / Swift / TS 三端一把扫）
 *
 * 为什么需要这一层：
 *   check-arch 管"结构有没有越界"，三端测试管"跑起来对不对"，但没人管
 *   "这个源文件到底有没有人验过"。agent 最容易漏的正是这一类：新加一个模块、
 *   逻辑写完、单测不写，门禁照样全绿，因为没有任何一条检查要求它存在。
 *
 * 判据不是覆盖率，是"有没有直接引用"：
 *   一个源文件只有在测试里被**直接提到**（同名测试文件、或按模块路径/类型名引用），
 *   才算"有直接验证"。没提到的一律报出来，人工判断是补测还是显式豁免。
 *   这样做的原因是覆盖率会被入口文件与装配代码抬高，看不出"哪块没人碰"。
 *
 * 用法：
 *   node scripts/check-test-gap.mjs                  打印缺口清单（默认不阻断）
 *   node scripts/check-test-gap.mjs --json           只输出 JSON，便于喂给 agent
 *   node scripts/check-test-gap.mjs --strict         有缺口即非零退出（暂不建议挂 pre-commit）
 *   node scripts/check-test-gap.mjs --lang py|swift|ts  只扫一端
 *
 * 豁免：
 *   scripts/test-gap-allow.json 形如 { "py": ["picore/picore/__main__.py"], ... }
 *   只允许豁免"入口/装配/常量"类文件，豁免表本身也要能被 review 看到。
 *
 * 局限（务必知道）：
 *   静态引用匹配。间接验证（A 被 B 用到、B 有测试）不算命中，所以报出来的
 *   大多是"真的没人直接验"，少量是"通过上游被覆盖"。它是排优先级工具，
 *   不是覆盖率替代品；最终判据仍是 check-all.sh 全绿。
 */
import fs from 'node:fs'
import path from 'node:path'
import { execSync } from 'node:child_process'

const ROOT = execSync('git rev-parse --show-toplevel', { encoding: 'utf8' }).trim()
process.chdir(ROOT)

const args = process.argv.slice(2)
const JSON_ONLY = args.includes('--json')
const STRICT = args.includes('--strict')
const langArgIdx = args.indexOf('--lang')
const ONLY_LANG = langArgIdx >= 0 ? args[langArgIdx + 1] : ''

const ALLOW_PATH = 'scripts/test-gap-allow.json'
let RAW_ALLOW = { py: [], swift: [], ts: [] }
if (fs.existsSync(ALLOW_PATH)) {
  try {
    RAW_ALLOW = { ...RAW_ALLOW, ...JSON.parse(fs.readFileSync(ALLOW_PATH, 'utf8')) }
  } catch (err) {
    console.error(`✗ ${ALLOW_PATH} 解析失败：${err.message}`)
    process.exit(2)
  }
}

// 每条豁免可以是纯路径字符串，也可以是 { path, note }：note 用来记「谁替它验的」。
// 缺 note 的豁免会在汇总里点名——豁免表变成垃圾场，通常就是从「写了路径、没写理由」开始的。
function toAllowMap(section) {
  const m = new Map()
  for (const item of section || []) {
    if (typeof item === 'string') m.set(item, '')
    else if (item && typeof item.path === 'string') m.set(item.path, item.note || '')
  }
  return m
}
const ALLOW = { py: toAllowMap(RAW_ALLOW.py), swift: toAllowMap(RAW_ALLOW.swift), ts: toAllowMap(RAW_ALLOW.ts) }
const allowTotal = ALLOW.py.size + ALLOW.swift.size + ALLOW.ts.size
const allowNoNote = [...ALLOW.py, ...ALLOW.swift, ...ALLOW.ts].filter(([, note]) => !note).length

function walk(dir, ext, out = []) {
  if (!fs.existsSync(dir)) return out
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      if (['node_modules', '__pycache__', 'dist', 'coverage', '.venv'].includes(entry.name)) continue
      walk(full, ext, out)
    } else if (entry.name.endsWith(ext)) {
      out.push(full)
    }
  }
  return out
}

function readAll(files) {
  return files.map((f) => ({ file: f, text: fs.readFileSync(f, 'utf8') }))
}

function hasDirectRef(stem, tests, extra = []) {
  // 1) 同名测试文件
  for (const t of tests) {
    const base = path.basename(t.file).replace(/\.(test|spec)\./, '.').toLowerCase()
    if (base.includes(stem.toLowerCase())) return t.file
  }
  // 2) 测试正文里直接提到标识符
  const word = new RegExp(`\\b${stem.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`)
  for (const t of tests) {
    if (word.test(t.text)) return t.file
  }
  // 3) 额外映射（例如模块路径 → 测试目录）
  for (const t of extra) {
    if (word.test(t.text)) return t.file
  }
  return ''
}

const results = []

// ---------------------------------------------------------------- Python
if (!ONLY_LANG || ONLY_LANG === 'py') {
  const srcFiles = walk('picore/picore', '.py').filter((f) => {
    const name = path.basename(f)
    return !name.startsWith('__') && !f.includes(`${path.sep}static${path.sep}`)
  })
  const testFiles = walk('picore/tests', '.py')
  const tests = readAll(testFiles)
  for (const src of srcFiles) {
    if (ALLOW.py.has(src)) continue
    const stem = path.basename(src, '.py')
    const hit = hasDirectRef(stem, tests)
    if (!hit) {
      results.push({ lang: 'py', source: src, tests: '', lines: fs.readFileSync(src, 'utf8').split('\n').length })
    }
  }
}

// ---------------------------------------------------------------- Swift
if (!ONLY_LANG || ONLY_LANG === 'swift') {
  const srcFiles = walk('macos/Sources', '.swift')
  // 验证面有两个：Tests（swift test 单测）+ PiMacSmoke（可执行端到端）。
  // 只算 Tests 会把 BridgeClient 这类"只有 smoke 才碰得到"的传输层报成缺口，
  // 现场核过：BridgeClient 在 Tests 里 0 命中、在 PiMacSmoke/main.swift 里被真实驱动。
  const testFiles = walk('macos/Tests', '.swift').concat(walk('macos/Sources/PiMacSmoke', '.swift'))
  const tests = readAll(testFiles)
  for (const src of srcFiles) {
    if (ALLOW.swift.has(src)) continue
    // PiMacApp 是 App 壳，SwiftUI 视图不做单测，靠 PiMacSmoke 端到端验
    if (src.includes(`${path.sep}PiMacApp${path.sep}`)) continue
    const stem = path.basename(src, '.swift')
    const hit = hasDirectRef(stem, tests)
    if (!hit) {
      results.push({ lang: 'swift', source: src, tests: '', lines: fs.readFileSync(src, 'utf8').split('\n').length })
    }
  }
}

// ---------------------------------------------------------------- TS
if (!ONLY_LANG || ONLY_LANG === 'ts') {
  const srcFiles = walk('web/src', '').filter((f) => /\.(ts|tsx)$/.test(f) && !/\.(test|spec)\.(ts|tsx)$/.test(f))
  const testFiles = walk('web/tests', '').filter((f) => /\.(ts|tsx)$/.test(f)).concat(
    walk('web/src', '').filter((f) => /\.(test|spec)\.(ts|tsx)$/.test(f)),
  )
  const tests = readAll(testFiles)
  for (const src of srcFiles) {
    if (ALLOW.ts.has(src)) continue
    if (src.endsWith('main.tsx')) continue // 入口，靠 App.shell 覆盖
    const stem = path.basename(src).replace(/\.(ts|tsx)$/, '')
    const hit = hasDirectRef(stem, tests)
    if (!hit) {
      results.push({ lang: 'ts', source: src, tests: '', lines: fs.readFileSync(src, 'utf8').split('\n').length })
    }
  }
}

results.sort((a, b) => b.lines - a.lines)

const byLang = {}
for (const r of results) {
  byLang[r.lang] = (byLang[r.lang] || 0) + 1
}

const payload = {
  scanned_at: new Date().toISOString(),
  head: execSync('git rev-parse --short HEAD', { encoding: 'utf8' }).trim(),
  total_gap: results.length,
  by_lang: byLang,
  gaps: results,
  limitation: '静态直接引用匹配；间接验证不算命中，用于排优先级，不是覆盖率替代',
}

if (JSON_ONLY) {
  console.log(JSON.stringify(payload, null, 2))
  process.exit(STRICT && results.length ? 1 : 0)
}

console.log('测试缺口扫描（无直接验证的源文件，按体量降序）')
console.log('-'.repeat(84))
if (!results.length) {
  console.log('✓ 三端每个源文件都有直接引用')
} else {
  for (const r of results) {
    console.log(`${r.lang.padEnd(6)}${String(r.lines).padStart(5)} 行  ${r.source}`)
  }
}
console.log('-'.repeat(84))
console.log(`合计缺口 ${results.length} 个` + (Object.keys(byLang).length ? `（${Object.entries(byLang).map(([k, v]) => `${k} ${v}`).join(' / ')}）` : ''))
console.log(`HEAD ${payload.head}　豁免 ${allowTotal} 个${allowNoNote ? `（其中 ${allowNoNote} 个没写 note，补上理由）` : ''}　表 ${fs.existsSync(ALLOW_PATH) ? ALLOW_PATH : '未建'}`)
console.log('口径：静态直接引用；间接验证不算命中。这里报出来不等于一定没覆盖，人工判断补测或豁免。')

if (STRICT && results.length) {
  console.error(`\n✗ STRICT：存在 ${results.length} 个缺口`)
  process.exit(1)
}
process.exit(0)
