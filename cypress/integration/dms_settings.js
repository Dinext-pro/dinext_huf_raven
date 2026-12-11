const run = Cypress.env("dmsSettings") ? describe : describe.skip;
run("DMS integration in Desk", () => {
    before(() => cy.task("assistantFixture", { language: "ru" }, { log: false }));
    it("loads Desk with all styles and renders the translated Frappe scope grid", () => {
        cy.login(0);
        cy.visit("/app/dinext");
        cy.get(".navbar", {timeout: 180000}).filter(":visible").should("have.css", "display", "flex");
        cy.get("#editorjs .codex-editor, #editorjs .ce-block", {timeout: 180000}).should("exist");
        cy.document({log: false}).then(async (doc) => {
            const css = [...doc.querySelectorAll('link[rel="stylesheet"]')];
            expect(css.length).to.be.greaterThan(0);
            expect(css.every((link) => Boolean(link.sheet))).to.equal(true);
            const loaded = new Set([...css.map((link) => link.href),
                ...doc.defaultView.performance.getEntriesByType("resource")
                    .filter((r) => /\.css(?:[?#]|$)/.test(r.name)).map((r) => r.name)]);
            for (const href of loaded) {
                const response = await doc.defaultView.fetch(href, {method: "HEAD"});
                expect(response.status, new URL(href).pathname).to.eq(200);
            }
            return "CSS checked " + loaded.size + ", active links " + css.length;
        }).then((report) => cy.task("assistantProgress", report));
        cy.visit("/app/dinext-ai-settings", {timeout: 180000});
        cy.window({log:false}).its("cur_frm.doc.doctype", {timeout: 160000, log: false}).should("equal", "Dinext AI Settings");
        cy.window({log:false}).then((win) => {
            expect(win.cur_frm.doc.__onload?.dms_category).to.equal("Document Category");
            expect(win.cur_frm.doc.dms_scopes.some((r) => r.agent.startsWith("Raven Scope QA "))).to.eq(true);
        });
        cy.get('[data-fieldname="dms_section"]').filter(":visible").as("section");
        cy.get("@section").contains("Поиск по документам DMS").click();
        cy.get('[data-fieldname="dms_scopes"]').filter(":visible").should("contain.text", "Ограничения поиска документов");
        cy.window().then((win) => {
            const grid = win.cur_frm.fields_dict.dms_scopes.grid;
            expect(grid.docfields.filter((f) => f.in_list_view).map((f) => f.fieldname))
                .to.deep.equal(["agent", "company", "category", "folder"]);

        });
        for (const theme of ["dark", "light"]) {
            cy.document().then((doc) => doc.documentElement.setAttribute("data-theme", theme));
            cy.get('[data-fieldname="dms_scopes"] .form-grid').filter(":visible").should("be.visible");
        }
    });
});
