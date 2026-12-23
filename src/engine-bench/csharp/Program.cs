// C# 게임 로직 벤치마크 (Unity 스크립팅 런타임의 대리 지표, .NET 단일 스레드)
//   ECS 스타일 엔티티 갱신 + 경로 탐색(A* 그리드) + GC 압력(짧은 수명 객체 할당)
using System; using System.Collections.Generic; using System.Diagnostics; using System.Numerics;
record struct Ent(Vector3 Pos, Vector3 Vel, float Hp);
static class P {
  // 각 구간을 먼저 1회(소규모) 실행해 JIT 티어링을 끝낸 뒤 측정 → JIT 컴파일 시간이 아니라 실행 성능을 비교
  static void Main() {
    Logic(2000, 10); AStar(64, new Random(1)); Gc(100_000);
    var sw = Stopwatch.StartNew();
    Logic(20000, 1500);
    double logic = sw.Elapsed.TotalSeconds; sw.Restart();
    var rnd = new Random(42); int found = 0; for (int q = 0; q < 400; q++) found += AStar(256, rnd);
    double path = sw.Elapsed.TotalSeconds; sw.Restart();
    long sum = Gc(10_000_000);
    double gc = sw.Elapsed.TotalSeconds;
    Console.WriteLine($"RESULT cs_logic_sec={logic:F4} cs_astar_sec={path:F4} cs_gc_sec={gc:F4} found={found} sum={sum}");
  }
  static long Gc(int n) { long sum = 0; for (int i = 0; i < n; i++) { var l = new List<int> { i, i + 1, i + 2 }; sum += l[1]; } return sum; }
  static float Logic(int count, int ticks) {
    var ents = new Ent[count]; var rnd = new Random(42);
    for (int i = 0; i < ents.Length; i++) ents[i] = new Ent(new(rnd.Next(500), 0, rnd.Next(500)), new(0.1f, 0, 0.05f), 100);
    for (int tick = 0; tick < ticks; tick++)
      for (int i = 0; i < ents.Length; i++) {
        var e = ents[i]; var p = e.Pos + e.Vel; if (p.X > 500) p.X -= 500;
        var j = (i * 7 + tick) % ents.Length;
        ents[i] = e with { Pos = p, Hp = Vector3.DistanceSquared(p, ents[j].Pos) < 4 ? e.Hp - 0.5f : e.Hp };
      }
    float hp = 0; foreach (var e in ents) hp += e.Hp; return hp;
  }
  static int AStar(int n, Random rnd) {
    var wall = new bool[n, n]; for (int i = 0; i < n * n / 4; i++) wall[rnd.Next(n), rnd.Next(n)] = true;
    wall[0, 0] = wall[n - 1, n - 1] = false;
    var g = new int[n, n]; for (int x = 0; x < n; x++) for (int y = 0; y < n; y++) g[x, y] = int.MaxValue;
    var pq = new PriorityQueue<(int, int), int>(); g[0, 0] = 0; pq.Enqueue((0, 0), 0);
    int[] dx = { 1, -1, 0, 0 }, dy = { 0, 0, 1, -1 };
    while (pq.TryDequeue(out var c, out _)) {
      if (c == (n - 1, n - 1)) return 1;
      for (int k = 0; k < 4; k++) {
        int nx = c.Item1 + dx[k], ny = c.Item2 + dy[k];
        if (nx < 0 || ny < 0 || nx >= n || ny >= n || wall[nx, ny]) continue;
        int ng = g[c.Item1, c.Item2] + 1;
        if (ng < g[nx, ny]) { g[nx, ny] = ng; pq.Enqueue((nx, ny), ng + (n - 1 - nx) + (n - 1 - ny)); }
      }
    }
    return 0;
  }
}
