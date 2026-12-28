const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const source = fs.readFileSync(path.join(__dirname, '../assets/setta-fechamento-navigation.js'), 'utf8');

// Deterministic simulation of Streamlit run/stale/route events.
function fixture({retain = true} = {}) {
  const callbacks = [];
  const listeners = {};
  let clock = 0, stale = false;
  const frames = [];
  const intro = {dataset: {settaRoute:'3', settaRetainOnUpdate:String(retain)}};
  const app = {dataset:{testScriptState:'notRunning'}};
  const root = {
    dataset:{},
    toggleAttribute(name, value) {
      const key = name.replace(/^data-/, '').replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      if (value) this.dataset[key] = '';
      else delete this.dataset[key];
    },
    hasAttribute(name) {
      const key = name.replace(/^data-/, '').replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      return Object.hasOwn(this.dataset, key);
    },
  };
  const ready = {closest:()=>null};
  const wrapper = {
    closest:()=>null,
    querySelector(selector) {
      if (selector.startsWith('[data-setta-aba-pronta=')) return ready;
      if (selector === '[data-stale="true"]') return stale ? {} : null;
      return null;
    }
  };
  class Element {}
  const document = {
    documentElement:root, body:{}, activeElement:null,
    addEventListener(type, listener) {listeners[type]=listener;},
    querySelectorAll:()=>[],
    querySelector(selector) {
      if (selector === '.setta-inv-intro') return intro;
      if (selector === '[data-testid="stApp"]') return app;
      if (selector === '.st-key-fm_route_body_' + intro.dataset.settaRoute) return wrapper;
      return null;
    }
  };
  class Observer {
    constructor(callback) {callbacks.push(callback);}
    observe() {}
    disconnect() {}
  }
  const context = {window:{}, document, Element, MutationObserver:Observer, AbortController,
    performance:{now:()=>clock}, requestAnimationFrame(fn){frames.push(fn);return frames.length;},
    cancelAnimationFrame() {}};
  vm.runInNewContext(source, context);
  function notify() {callbacks.at(-1)([]);}
  function tick(ms=16) {clock+=ms;frames.shift()?.();}
  return {root, intro, app, notify, tick, Element, listeners,
    stale(value){stale=value;}, active(key){return root.hasAttribute('data-setta-'+key);}};
}
test('same Kardex route retains previous content until new result finishes', () => {
  const f=fixture();
  f.app.dataset.testScriptState='running'; f.stale(true); f.notify();
  assert.equal(f.active('page-updating'),true);
  assert.equal(f.active('page-retained'),true);
  assert.equal(f.active('inventory-navigating'),false);
  f.tick(200);
  assert.equal(f.active('nav-placeholder'),true);
  f.app.dataset.testScriptState='notRunning'; f.stale(false); f.notify(); f.tick(); f.tick();
  assert.equal(f.active('page-updating'),false);
  assert.equal(f.active('page-retained'),false);
  assert.equal(f.active('nav-placeholder'),false);
  // Subsequent updates retain the same route again.
  f.stale(true); f.notify(); assert.equal(f.active('page-retained'),true);
});
test('switching page from Kardex does not retain stale route', () => {
  const f=fixture();
  f.app.dataset.testScriptState='running'; f.stale(true); f.notify();
  const button={disabled:false,closest:()=>({classList:['st-key-setta_nav_4']})};
  const clickTarget=new f.Element();
  clickTarget.closest=(s)=>s === '.st-key-setta_route_list button' ? button : null;
  f.listeners.click({target:clickTarget});
  assert.equal(f.active('page-retained'),false);
  assert.equal(f.active('inventory-navigating'),true);
  f.intro.dataset.settaRoute='4'; f.intro.dataset.settaRetainOnUpdate='false';
  f.app.dataset.testScriptState='notRunning'; f.stale(false); f.notify(); f.tick(); f.tick();
  assert.equal(f.active('page-updating'),false);
});
test('a callback changing routes and non-Kardex reruns do not retain content', () => {
  const f=fixture();
  f.app.dataset.testScriptState='running'; f.stale(true); f.notify();
  f.intro.dataset.settaRoute='4'; f.intro.dataset.settaRetainOnUpdate='false';
  f.tick();
  assert.equal(f.active('page-retained'),false);
  assert.equal(f.active('inventory-navigating'),true);
  const other=fixture({retain:false});
  other.app.dataset.testScriptState='running'; other.stale(true); other.notify();
  assert.equal(other.active('page-updating'),true);
  assert.equal(other.active('page-retained'),false);
});
