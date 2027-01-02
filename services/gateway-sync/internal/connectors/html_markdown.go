package connectors

import (
	"html"
	"regexp"
	"strings"
)

var (
	reScriptBlock = regexp.MustCompile(`(?is)<script\b[^>]*>.*?</script>`)
	reStyleBlock  = regexp.MustCompile(`(?is)<style\b[^>]*>.*?</style>`)
	reCodeMacro   = regexp.MustCompile(`(?is)<ac:structured-macro[^>]*ac:name="code"[^>]*>.*?(?:<ac:parameter[^>]*ac:name="language"[^>]*>(.*?)</ac:parameter>.*?)?<ac:plain-text-body><!\[CDATA\[(.*?)\]\]></ac:plain-text-body>.*?</ac:structured-macro>`)
	reInfoMacro   = regexp.MustCompile(`(?is)<ac:structured-macro[^>]*ac:name="(info|note|warning|tip)"[^>]*>.*?<ac:rich-text-body>(.*?)</ac:rich-text-body>.*?</ac:structured-macro>`)
	reBlockquote  = regexp.MustCompile(`(?is)<blockquote[^>]*>(.*?)</blockquote>`)
	reHeading     = regexp.MustCompile(`(?is)<h([1-6])[^>]*>(.*?)</h[1-6]>`)
	rePreCode     = regexp.MustCompile(`(?is)<pre[^>]*>(?:<code[^>]*>)?(.*?)(?:</code>)?</pre>`)
	reInlineCd    = regexp.MustCompile(`(?is)<code[^>]*>(.*?)</code>`)
	reStrong      = regexp.MustCompile(`(?is)<(?:strong|b)[^>]*>(.*?)</(?:strong|b)>`)
	reEm          = regexp.MustCompile(`(?is)<(?:em|i)[^>]*>(.*?)</(?:em|i)>`)
	reLink        = regexp.MustCompile(`(?is)<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>`)
	reTable       = regexp.MustCompile(`(?is)<table[^>]*>(.*?)</table>`)
	reTR          = regexp.MustCompile(`(?is)<tr[^>]*>(.*?)</tr>`)
	reCell        = regexp.MustCompile(`(?is)<t([hd])[^>]*>(.*?)</t[hd]>`)
	reLI          = regexp.MustCompile(`(?is)<li[^>]*>(.*?)</li>`)
	reP           = regexp.MustCompile(`(?is)<p[^>]*>(.*?)</p>`)
	reBR          = regexp.MustCompile(`(?is)<br\s*/?>`)
	reHR          = regexp.MustCompile(`(?is)<hr\s*/?>`)
	reStripTag    = regexp.MustCompile(`(?is)<[^>]+>`)
	reMultiNL     = regexp.MustCompile(`\n{3,}`)
)

// ConfluenceHTMLToMarkdown converts Confluence XHTML Storage Format into clean Markdown.
// It strips <script>/<style> blocks completely and preserves h1-h6 headings, GFM tables,
// code macros/blocks, lists, links, and blockquotes for Know AI's L2 table-preserving compiler.
func ConfluenceHTMLToMarkdown(title, storageHTML string) string {
	s := storageHTML

	// Safely strip script and style blocks including their contents first.
	s = reScriptBlock.ReplaceAllString(s, "")
	s = reStyleBlock.ReplaceAllString(s, "")

	// Extract code macros before generic tag stripping.
	s = reCodeMacro.ReplaceAllStringFunc(s, func(match string) string {
		parts := reCodeMacro.FindStringSubmatch(match)
		lang := ""
		body := ""
		if len(parts) > 1 {
			lang = strings.TrimSpace(parts[1])
		}
		if len(parts) > 2 {
			body = strings.Trim(parts[2], "\r\n")
		}
		return "\n\n```" + lang + "\n" + body + "\n```\n\n"
	})

	// Convert info/note/warning/tip macros into Markdown blockquotes.
	s = reInfoMacro.ReplaceAllStringFunc(s, func(match string) string {
		parts := reInfoMacro.FindStringSubmatch(match)
		kind := "NOTE"
		body := ""
		if len(parts) > 1 {
			kind = strings.ToUpper(strings.TrimSpace(parts[1]))
		}
		if len(parts) > 2 {
			body = strings.TrimSpace(stripTagsInline(parts[2]))
		}
		if body == "" {
			return ""
		}
		lines := strings.Split(body, "\n")
		for i, line := range lines {
			lines[i] = "> " + strings.TrimSpace(line)
		}
		return "\n\n> **" + kind + "**\n" + strings.Join(lines, "\n") + "\n\n"
	})

	// Convert HTML tables into header-intact GFM Markdown tables.
	s = reTable.ReplaceAllStringFunc(s, func(match string) string {
		sub := reTable.FindStringSubmatch(match)
		if len(sub) < 2 {
			return ""
		}
		return "\n\n" + htmlTableToGFM(sub[1]) + "\n\n"
	})

	// Convert HTML blockquotes.
	s = reBlockquote.ReplaceAllStringFunc(s, func(match string) string {
		parts := reBlockquote.FindStringSubmatch(match)
		if len(parts) < 2 {
			return ""
		}
		body := strings.TrimSpace(stripTagsInline(parts[1]))
		if body == "" {
			return ""
		}
		lines := strings.Split(body, "\n")
		for i, line := range lines {
			lines[i] = "> " + strings.TrimSpace(line)
		}
		return "\n\n" + strings.Join(lines, "\n") + "\n\n"
	})

	// Headings h1..h6
	s = reHeading.ReplaceAllStringFunc(s, func(match string) string {
		parts := reHeading.FindStringSubmatch(match)
		if len(parts) < 3 {
			return ""
		}
		level := int(parts[1][0] - '0')
		if level < 1 {
			level = 1
		}
		if level > 6 {
			level = 6
		}
		text := strings.TrimSpace(stripTagsInline(parts[2]))
		if text == "" {
			return ""
		}
		return "\n\n" + strings.Repeat("#", level) + " " + text + "\n\n"
	})

	s = rePreCode.ReplaceAllStringFunc(s, func(match string) string {
		parts := rePreCode.FindStringSubmatch(match)
		if len(parts) < 2 {
			return ""
		}
		body := html.UnescapeString(strings.Trim(parts[1], "\r\n"))
		return "\n\n```\n" + body + "\n```\n\n"
	})

	s = reLink.ReplaceAllStringFunc(s, func(match string) string {
		parts := reLink.FindStringSubmatch(match)
		if len(parts) < 3 {
			return ""
		}
		href := strings.TrimSpace(html.UnescapeString(parts[1]))
		label := strings.TrimSpace(stripTagsInline(parts[2]))
		if label == "" {
			label = href
		}
		if href == "" {
			return label
		}
		return "[" + label + "](" + href + ")"
	})

	s = reInlineCd.ReplaceAllStringFunc(s, func(match string) string {
		parts := reInlineCd.FindStringSubmatch(match)
		if len(parts) < 2 {
			return ""
		}
		return "`" + strings.TrimSpace(html.UnescapeString(reStripTag.ReplaceAllString(parts[1], ""))) + "`"
	})

	s = reStrong.ReplaceAllStringFunc(s, func(match string) string {
		parts := reStrong.FindStringSubmatch(match)
		if len(parts) < 2 {
			return ""
		}
		txt := strings.TrimSpace(stripTagsInline(parts[1]))
		if txt == "" {
			return ""
		}
		return "**" + txt + "**"
	})

	s = reEm.ReplaceAllStringFunc(s, func(match string) string {
		parts := reEm.FindStringSubmatch(match)
		if len(parts) < 2 {
			return ""
		}
		txt := strings.TrimSpace(stripTagsInline(parts[1]))
		if txt == "" {
			return ""
		}
		return "*" + txt + "*"
	})

	s = reLI.ReplaceAllStringFunc(s, func(match string) string {
		parts := reLI.FindStringSubmatch(match)
		if len(parts) < 2 {
			return ""
		}
		txt := strings.TrimSpace(stripTagsInline(parts[1]))
		if txt == "" {
			return ""
		}
		return "\n- " + txt
	})

	s = reHR.ReplaceAllString(s, "\n\n---\n\n")
	s = reBR.ReplaceAllString(s, "\n")
	s = reP.ReplaceAllStringFunc(s, func(match string) string {
		parts := reP.FindStringSubmatch(match)
		if len(parts) < 2 {
			return ""
		}
		txt := strings.TrimSpace(stripTagsInline(parts[1]))
		if txt == "" {
			return ""
		}
		return "\n\n" + txt + "\n\n"
	})

	s = reStripTag.ReplaceAllString(s, "")
	s = html.UnescapeString(s)
	s = strings.ReplaceAll(s, "\r\n", "\n")
	s = strings.ReplaceAll(s, "\u00a0", " ")
	s = reMultiNL.ReplaceAllString(s, "\n\n")
	s = strings.TrimSpace(s)

	title = strings.TrimSpace(title)
	if title != "" && !strings.HasPrefix(s, "# ") {
		if s == "" {
			return "# " + title + "\n"
		}
		return "# " + title + "\n\n" + s + "\n"
	}
	if s == "" {
		return ""
	}
	return s + "\n"
}

func htmlTableToGFM(tableInner string) string {
	trMatches := reTR.FindAllStringSubmatch(tableInner, -1)
	if len(trMatches) == 0 {
		return ""
	}
	rows := make([][]string, 0, len(trMatches))
	maxCols := 0
	for _, tr := range trMatches {
		cells := reCell.FindAllStringSubmatch(tr[1], -1)
		if len(cells) == 0 {
			continue
		}
		row := make([]string, 0, len(cells))
		for _, c := range cells {
			txt := strings.TrimSpace(stripTagsInline(c[2]))
			txt = strings.ReplaceAll(txt, "\n", " ")
			txt = strings.ReplaceAll(txt, "|", `\|`)
			row = append(row, txt)
		}
		if len(row) > maxCols {
			maxCols = len(row)
		}
		rows = append(rows, row)
	}
	if len(rows) == 0 || maxCols == 0 {
		return ""
	}
	padRow := func(r []string) string {
		padded := make([]string, maxCols)
		for i := 0; i < maxCols; i++ {
			if i < len(r) {
				padded[i] = r[i]
			}
		}
		return "| " + strings.Join(padded, " | ") + " |"
	}
	sep := make([]string, maxCols)
	for i := range sep {
		sep[i] = "---"
	}
	var b strings.Builder
	b.WriteString(padRow(rows[0]))
	b.WriteString("\n| ")
	b.WriteString(strings.Join(sep, " | "))
	b.WriteString(" |")
	for _, r := range rows[1:] {
		b.WriteString("\n")
		b.WriteString(padRow(r))
	}
	return b.String()
}

func stripTagsInline(raw string) string {
	s := reBR.ReplaceAllString(raw, "\n")
	s = reStripTag.ReplaceAllString(s, "")
	return html.UnescapeString(strings.ReplaceAll(s, "\u00a0", " "))
}

// ExtractMarkdownTitle returns the first H1 heading from Markdown text, or fallback if absent.
func ExtractMarkdownTitle(content, fallback string) string {
	for _, line := range strings.Split(content, "\n") {
		trimmed := strings.TrimSpace(line)
		if strings.HasPrefix(trimmed, "# ") {
			if t := strings.TrimSpace(strings.TrimPrefix(trimmed, "# ")); t != "" {
				return t
			}
		}
	}
	return fallback
}
