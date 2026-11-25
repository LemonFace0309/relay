import Foundation

/// One block of a Markdown reply. Text inside paragraphs, headings, list items and quotes is
/// still inline Markdown (bold, code spans, links), for `AttributedString(markdown:)` to style.
public enum MarkdownBlock: Hashable, Sendable {
    /// Lines of one paragraph, joined by newlines, as Claude Code shows them.
    case paragraph(String)
    case heading(level: Int, text: String)
    /// `marker` is "•" for a bullet or "3." for a numbered item; `indent` counts nesting levels.
    case listItem(marker: String, text: String, indent: Int)
    case quote(String)
    case code(language: String?, text: String)
    /// A table's lines as written, to show in a fixed-width font.
    case table([String])
    case rule
}

/// Splits Markdown into the blocks a native text view can draw one by one.
/// Native inline Markdown handles bold, code and links, but not lists, headings or code blocks.
public enum Markdown {
    public static func blocks(_ text: String) -> [MarkdownBlock] {
        var blocks: [MarkdownBlock] = []
        var run: (kind: Run, lines: [String])?
        var fence: (marker: String, language: String?, lines: [String])?

        func endRun() {
            guard let current = run else { return }
            switch current.kind {
            case .paragraph: blocks.append(.paragraph(current.lines.joined(separator: "\n")))
            case .quote: blocks.append(.quote(current.lines.joined(separator: "\n")))
            case .table: blocks.append(.table(current.lines))
            }
            run = nil
        }

        func add(_ line: String, to kind: Run) {
            if run?.kind != kind { endRun() }
            run = (kind, (run?.lines ?? []) + [line])
        }

        for raw in text.components(separatedBy: "\n") {
            let line = raw.hasSuffix("\r") ? String(raw.dropLast()) : raw
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if var open = fence {
                if trimmed.hasPrefix(open.marker) {
                    blocks.append(.code(language: open.language, text: open.lines.joined(separator: "\n")))
                    fence = nil
                } else {
                    open.lines.append(line)
                    fence = open
                }
                continue
            }
            if trimmed.hasPrefix("```") || trimmed.hasPrefix("~~~") {
                endRun()
                let language = trimmed.dropFirst(3).trimmingCharacters(in: .whitespaces)
                fence = (String(trimmed.prefix(3)), language.isEmpty ? nil : language, [])
            } else if trimmed.isEmpty {
                endRun()
            } else if let heading = heading(trimmed) {
                endRun()
                blocks.append(heading)
            } else if isRule(trimmed) {
                endRun()
                blocks.append(.rule)
            } else if trimmed.hasPrefix("|") {
                add(trimmed, to: .table)
            } else if trimmed.hasPrefix(">") {
                add(trimmed.dropFirst().trimmingCharacters(in: .whitespaces), to: .quote)
            } else if let item = listItem(line) {
                endRun()
                blocks.append(item)
            } else if run == nil, line.hasPrefix("  "), case .listItem(let marker, let itemText, let indent)? = blocks.last {
                // An indented line right after a list item continues it.
                blocks[blocks.count - 1] = .listItem(marker: marker, text: itemText + " " + trimmed, indent: indent)
            } else {
                add(trimmed, to: .paragraph)
            }
        }
        if let open = fence {
            blocks.append(.code(language: open.language, text: open.lines.joined(separator: "\n")))
        }
        endRun()
        return blocks
    }

    private enum Run { case paragraph, quote, table }

    private static func heading(_ line: String) -> MarkdownBlock? {
        let hashes = line.prefix { $0 == "#" }.count
        guard (1...6).contains(hashes), line.dropFirst(hashes).first == " " else { return nil }
        return .heading(level: hashes, text: line.dropFirst(hashes).trimmingCharacters(in: .whitespaces))
    }

    private static func isRule(_ line: String) -> Bool {
        let marks = line.filter { $0 != " " }
        guard marks.count >= 3, let mark = marks.first, "-*_".contains(mark) else { return false }
        return marks.allSatisfy { $0 == mark }
    }

    private static func listItem(_ line: String) -> MarkdownBlock? {
        let spaces = line.prefix { $0 == " " }.count
        let rest = line.dropFirst(spaces)
        if let mark = rest.first, "-*+".contains(mark), rest.dropFirst().first == " " {
            return .listItem(marker: "•", text: rest.dropFirst(2).trimmingCharacters(in: .whitespaces), indent: spaces / 2)
        }
        let digits = rest.prefix { $0.isASCII && $0.isNumber }
        let after = rest.dropFirst(digits.count)
        if (1...9).contains(digits.count), let mark = after.first, mark == "." || mark == ")", after.dropFirst().first == " " {
            return .listItem(marker: String(digits) + ".", text: after.dropFirst(2).trimmingCharacters(in: .whitespaces),
                             indent: spaces / 2)
        }
        return nil
    }
}
