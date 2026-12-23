# 세대별 엔진 벤치마크 Job (gen 라벨별 1개). src/07-run-engine-bench.sh 가 GEN 을 치환해 생성
apiVersion: batch/v1
kind: Job
metadata: { name: engine-bench-__GEN__, namespace: rl-bench }
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      nodeSelector: { gen: __GEN__ }
      tolerations: [{ key: gen-bench, operator: Exists, effect: NoSchedule }]
      containers:
        - name: bench
          image: mcr.microsoft.com/dotnet/sdk:9.0     # Debian 기반 멀티 아키텍처 (amd64/arm64)
          command: ["bash", "/code/run.sh"]
          env: [{ name: GEN, value: __GEN__ }]
          resources:                                   # 노드(8 vCPU) 를 사실상 단독 사용
            requests: { cpu: "7", memory: 10Gi }
          volumeMounts:
            - { name: code, mountPath: /code }
            - { name: code-cs, mountPath: /code-cs }
      volumes:
        - name: code
          configMap: { name: engine-code, items: [{key: run.sh, path: run.sh}, {key: physics_bench.gd, path: physics_bench.gd}, {key: bullet_bench.cpp, path: bullet_bench.cpp}] }
        - name: code-cs
          configMap: { name: engine-code, items: [{key: Program.cs, path: Program.cs}, {key: bench.csproj, path: bench.csproj}] }
