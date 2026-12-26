// Draw diagrams with Mermaid, for mermaid.lua: read a JSON array of diagrams from standard
// input, and write {"svgs": [...]} with the SVG of each, or {"failed": N, "message": "..."} for
// the first one, counted from 1, that Mermaid cannot draw.
//
// Mermaid draws in one page of the chrome-headless-shell that `md-doc-converter setup`
// installs, which the PDF printer also uses, with the settings in mermaid-config.json. The page
// gets Mermaid's modules from MD_DOC_CONVERTER_NODE_MODULES, the node_modules directory that
// setup installs, and nothing else: a diagram from elsewhere could otherwise tell its author when
// and where it was rendered, read a file, or reach addresses inside the network.
//
// Usage: node mermaid-render.mjs < diagrams.json
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname, extname, join, resolve, sep } from "node:path";
import { pathToFileURL } from "node:url";

// Where the page finds the modules. No request for it leaves this process.
const ORIGIN = "https://md-doc-converter.invalid";
const MERMAID = "mermaid/dist/mermaid.esm.min.mjs";
// The tidy-tree layout and ZenUML's diagrams, which Mermaid leaves to packages of their own.
const LAYOUTS = "@mermaid-js/layout-tidy-tree/dist/mermaid-layout-tidy-tree.esm.min.mjs";
const ZENUML = "@mermaid-js/mermaid-zenuml/dist/mermaid-zenuml.esm.min.mjs";
// The stylesheets that Mermaid expects of its page: Font Awesome's icons, KaTeX's for math, and
// the fonts that C4 and journey diagrams name, and that a diagram can choose as Mermaid's own.
const STYLESHEETS = [
	"@fortawesome/fontawesome-free/css/fontawesome.min.css",
	"@fortawesome/fontawesome-free/css/brands.min.css",
	"@fortawesome/fontawesome-free/css/regular.min.css",
	"@fortawesome/fontawesome-free/css/solid.min.css",
	"@fontsource-variable/recursive/index.css",
	"@fontsource/open-sans/400.css",
	"@fontsource/open-sans/400-italic.css",
	"katex/dist/katex.min.css",
];

// A stylesheet of the npm package that *path* begins with, holding its WOFF2 fonts as data URIs,
// and the package's license.
async function stylesheet(nodeModules, path) {
	const file = join(nodeModules, path);
	let css = await readFile(file, "utf8");
	for (const [source] of css.matchAll(/src:[^;}]*/g)) {
		const [, font] = source.match(/url\(["']?([^"')]*\.woff2)["']?\)/) ?? [];
		if (!font) continue;
		const data = await readFile(join(dirname(file), font), "base64");
		css = css.replace(source, () => `src:url(data:font/woff2;base64,${data}) format("woff2")`);
	}
	const name = path.split("/").slice(0, path.startsWith("@") ? 2 : 1);
	const license = await Promise.any(
		["LICENSE", "LICENSE.txt"].map((entry) => readFile(join(nodeModules, ...name, entry), "utf8")),
	);
	return { css, license };
}

// In the page: load Mermaid, its packages and the stylesheets with their fonts.
async function load({ mermaidUrl, layoutsUrl, zenumlUrl, stylesheets, config }) {
	for (const { css, license } of stylesheets) {
		const style = document.createElement("style");
		style.textContent = css;
		style.license = license;
		document.head.append(style);
	}
	// Mermaid measures a label before it would wait for the label's font.
	await Promise.all([...document.fonts].map((font) => font.load()));
	const [{ default: mermaid }, { default: layouts }, { default: zenuml }] = await Promise.all(
		[mermaidUrl, layoutsUrl, zenumlUrl].map((url) => import(url)),
	);
	await mermaid.registerExternalDiagrams([zenuml]);
	mermaid.registerLayoutLoaders(layouts);
	mermaid.initialize({ startOnLoad: false, ...config });
	window.mermaid = mermaid;
}

// In the page: draw *diagram*; return its SVG as XML, with the fonts and the rules of the page's
// stylesheets that it uses, or Mermaid's message.
async function draw(diagram) {
	const container = document.getElementById("container");
	container.replaceChildren();
	try {
		const { svg } = await window.mermaid.render("my-svg", diagram, container);
		container.innerHTML = svg;
	} catch (error) {
		return { message: String(error) };
	}
	const svg = container.querySelector("svg");
	svg.style.backgroundColor = "white";

	const names = (list) => list.split(",").map((name) => name.trim().replace(/^["']|["']$/g, ""));
	const families = new Set();
	for (const element of svg.querySelectorAll("*")) {
		const text = [...element.childNodes].some((node) => node.nodeType === Node.TEXT_NODE);
		// An icon is the text of its element's ::before.
		if (text || getComputedStyle(element, "::before").content !== "none") {
			for (const name of names(getComputedStyle(element).fontFamily)) families.add(name);
		}
	}
	const applies = (selector) => svg.querySelector(selector.replace(/::?(?:before|after)/g, ""));
	for (const style of document.head.querySelectorAll("style")) {
		if (style.license === undefined) continue;
		const rules = [...style.sheet.cssRules];
		const used = rules.filter((rule) => {
			if (rule instanceof CSSFontFaceRule) {
				return names(rule.style.fontFamily).some((name) => families.has(name));
			}
			return rule instanceof CSSStyleRule && applies(rule.selectorText);
		});
		if (used.length === 0) continue;
		// The rules that apply can need the root's variables and rules such as @keyframes.
		const shared = (rule) =>
			rule instanceof CSSStyleRule
				? rule.selectorText.includes(":root")
				: !(rule instanceof CSSFontFaceRule);
		const kept = rules.filter((rule) => used.includes(rule) || shared(rule));
		const embedded = document.createElementNS(svg.namespaceURI, "style");
		const license = style.license.replaceAll("*/", "* /");
		embedded.textContent = `/* ${license} */\n${kept.map((rule) => rule.cssText).join("\n")}`;
		svg.querySelector("style").after(embedded);
	}
	return { svg: new XMLSerializer().serializeToString(svg) };
}

async function main() {
	if (!process.env.MD_DOC_CONVERTER_NODE_MODULES) {
		throw new Error("MD_DOC_CONVERTER_NODE_MODULES is not set");
	}
	const nodeModules = resolve(process.env.MD_DOC_CONVERTER_NODE_MODULES);
	const chunks = [];
	for await (const chunk of process.stdin) {
		chunks.push(chunk);
	}
	const diagrams = JSON.parse(Buffer.concat(chunks).toString("utf8"));
	const config = JSON.parse(
		await readFile(new URL("mermaid-config.json", import.meta.url), "utf8"),
	);
	const stylesheets = await Promise.all(
		STYLESHEETS.map((path) => stylesheet(nodeModules, path)),
	);
	const installed = createRequire(join(nodeModules, "_"));
	const { default: puppeteer } = await import(pathToFileURL(installed.resolve("puppeteer")).href);

	const browser = await puppeteer.launch({
		headless: "shell",
		// A proxy at a closed port, for loopback addresses too, fails what gets past `serve`.
		args: ["--proxy-server=127.0.0.1:9", "--proxy-bypass-list=<-loopback>"],
	});
	try {
		const page = await browser.newPage();
		let errors = [];
		page.on("console", (message) => {
			if (message.type() === "error") errors.push(message.text());
		});
		const serve = async (request) => {
			const url = new URL(request.url());
			if (url.protocol === "data:") return request.continue();
			if (url.origin !== ORIGIN) return request.abort("blockedbyclient");
			if (url.pathname === "/") {
				const body = '<!doctype html><html><body><div id="container"></div></body></html>';
				return request.respond({ contentType: "text/html", body });
			}
			const file = resolve(nodeModules, `.${decodeURIComponent(url.pathname)}`);
			if (extname(file) !== ".mjs" || !file.startsWith(nodeModules + sep)) {
				return request.abort("blockedbyclient");
			}
			return request.respond({ contentType: "text/javascript", body: await readFile(file) });
		};
		await page.setRequestInterception(true);
		page.on("request", (request) => {
			serve(request).catch(() => request.abort("failed").catch(() => {}));
		});
		await page.goto(`${ORIGIN}/`);
		const [mermaidUrl, layoutsUrl, zenumlUrl] = [MERMAID, LAYOUTS, ZENUML].map(
			(path) => `${ORIGIN}/${path}`,
		);
		await page.evaluate(load, { mermaidUrl, layoutsUrl, zenumlUrl, stylesheets, config });

		const svgs = [];
		for (const diagram of diagrams) {
			errors = [];
			const drawn = await page
				.evaluate(draw, diagram)
				.catch((error) => ({ message: error.message }));
			if (drawn.message !== undefined) {
				const message = [...errors, drawn.message].join("\n");
				return { failed: svgs.length + 1, message };
			}
			svgs.push(drawn.svg);
		}
		return { svgs };
	} finally {
		await browser.close();
	}
}

try {
	const result = await main();
	process.stdout.write(JSON.stringify(result));
} catch (error) {
	console.error(`mermaid-render.mjs: ${error.message} (run md-doc-converter setup)`);
	process.exitCode = 1;
}
