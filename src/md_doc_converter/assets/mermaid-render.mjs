// Draw diagrams with Mermaid, for mermaid.lua: read a JSON array of diagrams from standard
// input, and write {"diagrams": [{"svg": "...", "warnings": ["..."]}, ...]}, or
// {"failed": N, "message": "..."} for the first one, counted from 1, that cannot be drawn.
//
// Mermaid needs no browser, and requests nothing. It is loaded from MD_DOC_CONVERTER_NODE_MODULES,
// the node_modules directory that `md-doc-converter setup` installs.
//
// Usage: node mermaid-render.mjs < diagrams.json
import { createRequire } from "node:module";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

// The Font Awesome icons that each prefix names, as in fab:fa-github.
const ICONS = { fa: "solid", fas: "solid", far: "regular", fab: "brands" };

async function draw(mermaid, diagram) {
	const { svg, width, height, warnings } = await mermaid.render("diagram", diagram);
	const [, image] = svg.match(/<image [^>]*?href="(?!data:)([^"]*)"/) ?? [];
	if (image) {
		throw new Error(`An image in a diagram must be a data: URL, not ${image}`);
	}
	return {
		// Mermaid makes some types of diagram as wide as the page, which leaves an image no size.
		svg: svg.replace(/^(<svg [^>]*?)width="100%"/, `$1width="${width}" height="${height}"`),
		warnings: warnings.map((warning) => warning.message),
	};
}

async function main() {
	if (!process.env.MD_DOC_CONVERTER_NODE_MODULES) {
		throw new Error("MD_DOC_CONVERTER_NODE_MODULES is not set");
	}
	const installed = createRequire(join(process.env.MD_DOC_CONVERTER_NODE_MODULES, "_"));
	const module = pathToFileURL(installed.resolve("@mermaid-js/mermaid-max"));
	const { default: mermaid } = await import(module.href);
	mermaid.registerIconPacks(
		Object.entries(ICONS).map(([name, style]) => ({
			name,
			loader: () => installed(`@iconify-json/fa7-${style}/icons.json`),
		})),
	);
	const chunks = [];
	for await (const chunk of process.stdin) {
		chunks.push(chunk);
	}
	const diagrams = [];
	for (const diagram of JSON.parse(Buffer.concat(chunks).toString("utf8"))) {
		try {
			diagrams.push(await draw(mermaid, diagram));
		} catch (error) {
			return { failed: diagrams.length + 1, message: error.message };
		}
	}
	return { diagrams };
}

try {
	process.stdout.write(JSON.stringify(await main()));
} catch (error) {
	console.error(`mermaid-render.mjs: ${error.message} (run md-doc-converter setup)`);
	process.exitCode = 1;
}
