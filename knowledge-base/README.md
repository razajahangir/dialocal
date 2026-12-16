# Knowledge base

Sample documents for the assistant's knowledge base (RagFerret). `clinic/` is the `clinic`
collection the voice service searches (RAG_COLLECTION). To load it again from scratch:

    curl -s -XPOST 127.0.0.1:8090/collections -H 'content-type: application/json' \
         -d '{"name": "clinic", "fts_language": "english"}'
    curl -s -XPOST 127.0.0.1:8090/collections/clinic/documents \
         -F files=@clinic/hours.md -F files=@clinic/policies.md -F files=@clinic/prices.md

Uploading a file with the same name again replaces it.
