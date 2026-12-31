import CoreGraphics

/// Qual campo de texto da janela é o da marca que fica atrás dele, do mesmo tamanho.
public enum CampoDaMarca {
    /// Só a moldura igual serve: encostar ou se sobrepor pode ser o campo vizinho.
    /// Sem nenhuma, com mais de uma ou com a marca ainda sem tamanho, não escolhe.
    public static func indice(marca: CGRect, molduras: [CGRect]) -> Int? {
        guard !marca.isEmpty else { return nil }
        let iguais = molduras.indices.filter { i in
            let m = molduras[i]
            return abs(m.minX - marca.minX) < 1 && abs(m.minY - marca.minY) < 1
                && abs(m.width - marca.width) < 1 && abs(m.height - marca.height) < 1
        }
        return iguais.count == 1 ? iguais[0] : nil
    }
}
