import XCTest
@testable import GastoCore

/// De quem é a marca do Desfazer, quando há vários campos de texto na mesma janela.
final class CampoDaMarcaTests: XCTestCase {
    private let marca = CGRect(x: 26, y: 200, width: 500, height: 52)

    func testAchaOCampoDaMesmaMolduraENaoOVizinho() {
        let vizinho = marca.offsetBy(dx: 0, dy: 94), outro = marca.offsetBy(dx: 0, dy: -94)
        XCTAssertEqual(CampoDaMarca.indice(marca: marca, molduras: [vizinho, marca, outro]), 1)
        XCTAssertEqual(CampoDaMarca.indice(marca: marca, molduras: [marca.offsetBy(dx: 0.4, dy: -0.4)]), 0)
    }

    func testCampoQueEncostaOuSeSobrepoeNaoServe() {
        XCTAssertNil(CampoDaMarca.indice(marca: marca, molduras: [marca.offsetBy(dx: 0, dy: 52)]))
        XCTAssertNil(CampoDaMarca.indice(marca: marca, molduras: [marca.offsetBy(dx: 0, dy: 10)]))
        XCTAssertNil(CampoDaMarca.indice(marca: marca, molduras: [marca.insetBy(dx: 0, dy: -6)]))
    }

    func testSemTamanhoOuCampoAusenteNaoAchaNenhum() {
        XCTAssertNil(CampoDaMarca.indice(marca: .zero, molduras: [.zero, marca]))
        XCTAssertNil(CampoDaMarca.indice(marca: marca, molduras: []))
    }

    func testNaDuvidaEntreDoisNaoEscolhe() {
        XCTAssertNil(CampoDaMarca.indice(marca: marca, molduras: [marca, marca]))
    }
}
