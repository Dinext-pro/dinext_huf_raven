const run = Cypress.env("dmsSettings") ? describe : describe.skip;
const scopes = "custom_dinext_raven_dms_scopes";

run("Assistant settings in Desk", () => {
    let fixture;
    before(() => {
        cy.task("assistantFixture", {language: "ru"}, {log: false}).then((data) => {
            fixture = data;
        });
    });

    it("loads Desk styles and shows the transcript author only for a speech-only agent", () => {
        cy.login("settings");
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

        cy.visit("/app/dinext-ai-settings");
        cy.window({log:false}).its("cur_frm.doc.doctype", {timeout: 160000, log: false}).should("eq", "Dinext AI Settings");
        cy.window({log:false}).then(({cur_frm: frm}) => {
            expect(frm.doc.dictation_agent).to.eq(fixture.scopeFixture.chat_agent);
            for (const field of ["agent", "raven_bot", "provider_details", "dms_scopes"]) {
                expect(frm.fields_dict[field]).to.be.undefined;
            }
            for (const field of ["yandex_folder_id", "yandex_account_id", "yandex_key_id"]) {
                expect(frm.fields_dict[field].df.hidden).to.eq(1);
            }
        });
        cy.get('[data-fieldname="transcription_author"]:visible').should("not.exist");
        cy.window({log: false}).then(({cur_frm: frm}) => frm.set_value("dictation_agent", fixture.scopeFixture.agent));
        cy.get('[data-fieldname="transcription_author"]').should("be.visible");
        cy.window({log: false}).then(({cur_frm: frm}) => {
            const authors = frm.fields_dict.transcription_author.get_query().filters.name[1];
            expect(authors).to.include(fixture.bot);
            expect(authors).to.not.include(fixture.scopeFixture.agent);
        });
    });

    it("saves two standard scope rows for a single agent on the DMS form", () => {
        const {agent, company, category} = fixture.scopeFixture;
        cy.login("settings");
        cy.visit("/app/document-management-settings");
        cy.window({log: false}).its("cur_frm.doc.doctype", {timeout: 160000, log: false})
            .should("eq", "Document Management Settings");
        cy.get('[data-fieldname="custom_dinext_raven_dms_search"]').filter(":visible")
            .contains(/DMS Document Search|Поиск по документам DMS/).click();
        for (const theme of ["dark", "light"]) {
            cy.document().then((doc) => doc.documentElement.setAttribute("data-theme", theme));
            cy.get('[data-fieldname="' + scopes + '"] .form-grid').should("be.visible");
        }
        cy.window({log:false}).then(({cur_frm: frm}) => {
            expect(frm.doc.__onload?.dms_category).to.equal("Document Category");
            const grid = frm.fields_dict[scopes].grid;
            expect(grid.docfields.filter((f) => f.in_list_view).map((f) => f.fieldname))
                .to.deep.equal(["agent", "company", "category", "folder"]);
            frm.add_child(scopes, {agent, company});
            // Clear the default company so this rule only filters by category.
            frm.add_child(scopes, {agent, company: "", category, category_type: frm.doc.__onload.dms_category});
            frm.refresh_field(scopes);
            frm.dirty();
            return frm.save();
        });
        cy.reload();
        cy.window({log:false}).its("cur_frm.doc." + scopes, {timeout: 160000, log: false})
            .should((rows) => {
                const matching = rows.filter((row) => row.agent === agent);
                expect(matching).to.have.length(2);
                expect(matching.map((row) => [row.company || "", row.category || ""]))
                    .to.deep.equal([[company, ""], ["", category]]);
            });
    });
});
