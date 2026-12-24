```
curl http://localhost:4000/v1/chat/completions \
  -H "Authorization: Bearer <복사한 master key>" \
  -H "Content-Type: application/json" \
  -d '{"model":"opus","messages":[{"role":"user","content":"안녕"}]}'
```
