using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using Accessibility;

public static class AuraAccessibleTree
{
    private const int Outline = 0x23;
    private const uint ClientObject = 0xFFFFFFFC;
    private const uint TreeGetNextItem = 0x110A;
    private const uint TreeGetCount = 0x1105;
    private const uint TreeItemToAccessibleId = 0x112B;
    private const int Root = 0;
    private const int NextSibling = 1;
    private const int FirstChild = 4;

    [DllImport("oleacc.dll")]
    private static extern int AccessibleObjectFromWindow(IntPtr hwnd, uint id, ref Guid iid,
        [MarshalAs(UnmanagedType.Interface)] out IAccessible accessible);

    [DllImport("user32.dll", CharSet = CharSet.Auto)]
    private static extern IntPtr SendMessageTimeout(IntPtr window, uint message, IntPtr wParam, IntPtr lParam,
        uint flags, uint time, out IntPtr result);

    public sealed class Row
    {
        public int Level { get; set; }
        public string Name { get; set; }
        public string Description { get; set; }
    }

    public static Row[] Read(IntPtr window)
    {
        var iid = typeof(IAccessible).GUID;
        IAccessible tree;
        int hr = AccessibleObjectFromWindow(window, ClientObject, ref iid, out tree);
        Marshal.ThrowExceptionForHR(hr);
        if (tree == null || Convert.ToInt32(tree.get_accRole(0)) != Outline)
            throw new InvalidOperationException("The native control does not expose an accessible tree.");

        int count = Send(window, TreeGetCount, IntPtr.Zero, IntPtr.Zero).ToInt32();
        var rows = new List<Row>(count);
        IntPtr root = Send(window, TreeGetNextItem, new IntPtr(Root), IntPtr.Zero);
        Collect(window, tree, root, 0, rows, count);
        if (rows.Count != count)
            throw new InvalidOperationException("The assembly tree changed or not all native items were accessible.");
        return rows.ToArray();
    }

    private static void Collect(IntPtr window, IAccessible tree, IntPtr item, int level, List<Row> rows, int count)
    {
        while (item != IntPtr.Zero)
        {
            if (level > 40 || rows.Count >= count)
                throw new InvalidOperationException("The assembly tree changed during the read.");
            int id = Send(window, TreeItemToAccessibleId, item, IntPtr.Zero).ToInt32();
            if (id <= 0)
                throw new InvalidOperationException("A native tree item has no accessibility identifier.");
            var row = new Row { Name = tree.get_accName(id), Level = level };
            try { row.Description = tree.get_accDescription(id); }
            catch (COMException) { }
            rows.Add(row);
            var child = Send(window, TreeGetNextItem, new IntPtr(FirstChild), item);
            Collect(window, tree, child, level + 1, rows, count);
            item = Send(window, TreeGetNextItem, new IntPtr(NextSibling), item);
        }
    }

    private static IntPtr Send(IntPtr window, uint message, IntPtr wParam, IntPtr lParam)
    {
        IntPtr result;
        if (SendMessageTimeout(window, message, wParam, lParam, 2, 2000, out result) == IntPtr.Zero)
            throw new InvalidOperationException("The assembly tree did not respond.");
        return result;
    }
}
