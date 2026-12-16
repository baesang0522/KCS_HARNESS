const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.join(__dirname, '../../src/static/excel');

class Element {
    constructor(tag, attrs = {}) {
        this.tagName = tag; this.attrs = attrs; this.children = []; this.parentNode = null;
        this.listeners = {}; this.dataset = {}; this._value = attrs.value || ''; this.style = {}; this.hidden = 'hidden' in attrs;
        this.disabled = false; this.readOnly = false; this._text = '';
        this.classList = {add: name => { this.attrs.class = ((this.attrs.class || '') + ' ' + name).trim(); }};
    }
    get value() { return this.tagName === 'select' ? (this._value || this.children.find(c => c.selected)?.value || this.children[0]?.value || '') : this._value; }
    set value(value) { this._value = String(value); if (this.tagName === 'select') this.children.forEach(c => { c.selected = c.value === this._value; }); }
    cloneNode(deep) {
        const result = new Element(this.tagName, {...this.attrs});
        result._value=this._value;result._text=this._text;result.checked=this.checked;result.disabled=this.disabled;
        if(deep)this.children.forEach(child=>result.appendChild(child.cloneNode(true)));
        return result;
    }
    get parentElement() { return this.parentNode; }
    contains(node) { return this === node || this.children.some(child => child.contains(node)); }
    replaceChildren(...nodes) { this.textContent = ''; nodes.forEach(node => this.appendChild(node)); }
    get selectedOptions() { return this.children.filter(child => child.selected || child.value === this.value); }
    get nextSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] || null; }
    get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
    set textContent(value) { this._text = value; if (this.tagName === 'select') this._value = ''; this.children.forEach(child => { child.parentNode = null; }); this.children = []; }
    set className(value) { this.attrs.class = value; }
    get className() { return this.attrs.class || ''; }
    getAttribute(name) { return this.attrs[name] ?? null; }
    setAttribute(name, value) { this.attrs[name] = value; }
    appendChild(child) { return this.insertBefore(child, null); }
    remove() {
        if (!this.parentNode) return;
        const siblings = this.parentNode.children;
        siblings.splice(siblings.indexOf(this), 1);
        this.parentNode = null;
    }
    insertBefore(child, next) {
        if (child.parentNode) child.parentNode.children.splice(child.parentNode.children.indexOf(child), 1);
        const index = next ? this.children.indexOf(next) : this.children.length;
        if (index < 0) throw new Error('reference node is not a child');
        this.children.splice(index, 0, child); child.parentNode = this; return child;
    }
    addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
    async emit(type, fields = {}) {
        const event = {type, target: this, preventDefault() {}, ...fields};
        for (const handler of this.listeners[type] || []) await handler.call(this, event);
    }
    focus() { this.focused = true; }
    querySelectorAll(selector) {
        const selectors = selector.split(',').map(value => value.trim());
        const matches = (node, value) => {
            if (value[0] === '.') return node.className.split(' ').includes(value.slice(1));
            const parsed = value.match(/^(\w+)?(?:\[([\w-]+)(?:="([^"]*)")?\])?$/);
            return !!parsed && (!parsed[1] || node.tagName === parsed[1]) &&
                (!parsed[2] || parsed[2] in node.attrs && (parsed[3] === undefined || node.attrs[parsed[2]] === parsed[3]));
        };
        const found = [];
        const visit = node => node.children.forEach(child => { if (selectors.some(value => matches(child, value))) found.push(child); visit(child); });
        visit(this); return found;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

function createDOM(html = fs.readFileSync(path.join(root, 'taskpane.html'), 'utf8')) {
    const document = new Element('document'), stack = [document];
    html = html.replace('__REQUEST_ID_KEY__', require('node:crypto').randomBytes(32).toString('hex'));
    html = html.replace(/<!--[\s\S]*?-->/g, '');
    for (const match of html.matchAll(/<(\/?)([a-z][\w-]*)([^>]*)>/gi)) {
        const [, closing, tag, rest] = match;
        if (closing) { while (stack.length > 1 && stack.pop().tagName !== tag) {} continue; }
        const attrs = {};
        for (const attr of rest.matchAll(/([\w-]+)(?:="([^"]*)")?/g)) attrs[attr[1]] = attr[2] ?? '';
        const node = new Element(tag, attrs); stack.at(-1).appendChild(node);
        if (!['meta', 'link', 'input', 'img', 'br', 'hr'].includes(tag) && !rest.endsWith('/')) stack.push(node);
    }
    document.getElementById = id => document.querySelector(`[id="${id}"]`);
    document.createElement = tag => new Element(tag);
    document.createTextNode = text => { const node = new Element('#text'); node.textContent = text; return node; };
    const messages = JSON.parse(fs.readFileSync(path.join(__dirname, '../../src/services/error_messages.json'), 'utf8'));
    document.getElementById('server-error-messages').textContent = JSON.stringify(messages);
    const values = new Map();
    const localStorage = {getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key)};
    const window = {errorMessages: messages, setTimeout: () => 1, clearTimeout() {}, markdownRenderer: {render: (node, text) => { node.textContent = text; }}};
    const sandbox = vm.createContext({window, document, localStorage, navigator: {userAgent: 'test'}, TextEncoder, Uint8Array, performance, setTimeout, AbortController, DOMException, console});
    const h = {window, document, localStorage, sandbox,
        load: file => vm.runInContext(fs.readFileSync(path.join(root, file), 'utf8'), sandbox, {filename: file})};
    // 기존 작업표를 사용하는 계산 테스트는 제거된 복구 버튼 대신 내부 준비 동작을 호출한다.
    h.captureWorkspaceActions = () => {
        const create = window.createWorkspaceUI;
        window.createWorkspaceUI = (...args) => {
            const ui = create(...args), bind = ui.bind;
            ui.bind = handlers => { h.workspaceActions = handlers; bind(handlers); };
            return ui;
        };
    };
    h.load('vendor/sha256.min.js');
    h.load('common/json_digest.js');
    h.load('chat/task_messages.js');
    h.messages = window.createTaskMessages({enterConversation() {}, isBusy: () => false,
        appendMessage(role, text) { const message = document.createElement('div'), body = document.createElement('div');
            body.className = 'message-body'; body.textContent = text; message.appendChild(body);
            document.getElementById('conversation').appendChild(message); return message; }});
    h.chatText = () => document.getElementById('conversation').textContent;
    h.action = label => document.getElementById('conversation').querySelectorAll('button').findLast(b => b.textContent === label && !b.disabled);
    return h;
}
module.exports = {createDOM};
