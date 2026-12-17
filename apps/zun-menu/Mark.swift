import AppKit

enum Mark {
    private static func draw(_ ctx: CGContext, size: CGFloat, template: Bool) {
        ctx.scaleBy(x: size / 100, y: size / 100)
        if !template {
            let tile = CGPath(roundedRect: CGRect(x: 9, y: 9, width: 82, height: 82),
                              cornerWidth: 18, cornerHeight: 18, transform: nil)
            ctx.addPath(tile)
            ctx.setFillColor(CGColor(srgbRed: 36 / 255, green: 36 / 255, blue: 37 / 255, alpha: 1))
            ctx.fillPath()
            ctx.translateBy(x: 9, y: 9)
            ctx.scaleBy(x: 0.82, y: 0.82)
        }
        func point(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: 100 - y) }
        // Thicken the single contour at status-bar and small Finder sizes.
        let ink = CGColor(gray: template ? 0 : 1, alpha: 1)
        let width: CGFloat = template || size <= 20 ? 8 : size <= 40 ? 6 : 3.6
        ctx.setStrokeColor(ink)
        ctx.setLineWidth(width)
        ctx.setLineJoin(.round)
        ctx.setLineCap(.round)
        ctx.move(to: point(30, 60))
        ctx.addCurve(to: point(43, 37), control1: point(31, 51), control2: point(35, 44))
        ctx.addQuadCurve(to: point(43, 12), control: point(39, 25))
        ctx.addQuadCurve(to: point(60, 26), control: point(54, 16))
        ctx.addCurve(to: point(87, 39), control1: point(72, 26), control2: point(74, 38))
        ctx.addQuadCurve(to: point(70, 53), control: point(84, 50))
        ctx.addCurve(to: point(76, 85), control1: point(65, 62), control2: point(76, 72))
        ctx.addLine(to: point(58, 85))
        ctx.addCurve(to: point(13, 51), control1: point(27, 89), control2: point(8, 77))
        ctx.addCurve(to: point(58, 85), control1: point(23, 68), control2: point(53, 53))
        ctx.strokePath()
        let radius = max(2.7, width / 2)
        ctx.setFillColor(ink)
        ctx.fillEllipse(in: CGRect(x: 68 - radius, y: 62 - radius, width: 2 * radius, height: 2 * radius))
    }

    static let menu: NSImage = {
        let image = NSImage(size: NSSize(width: 18, height: 18), flipped: false) { rect in
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            context.saveGState()
            draw(context, size: rect.width, template: true)
            context.restoreGState()
            return true
        }
        image.isTemplate = true
        return image
    }()

    static func export(to directory: URL) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        for side in [16, 32, 128, 256, 512] {
            for scale in [1, 2] {
                let pixels = side * scale
                guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                          bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                          colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0),
                      let context = NSGraphicsContext(bitmapImageRep: bitmap) else { throw CocoaError(.fileWriteUnknown) }
                context.cgContext.clear(CGRect(x: 0, y: 0, width: pixels, height: pixels))
                draw(context.cgContext, size: CGFloat(pixels), template: false)
                guard let data = bitmap.representation(using: .png, properties: [:]) else {
                    throw CocoaError(.fileWriteUnknown)
                }
                let suffix = scale == 2 ? "@2x" : ""
                try data.write(to: directory.appendingPathComponent("icon_\(side)x\(side)\(suffix).png"))
            }
        }
    }
}
